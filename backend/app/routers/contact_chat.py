"""
Contact AI Chat router — context-aware OSINT advisor for a specific contact.
Streams SSE; builds numbered source list from internal data + live web search
so the AI can cite [N] inline and produce a ## Fonti section with URLs.
Uses perplexity/sonar (real-time web search) when available, falls back to
standard models fed with pre-fetched DuckDuckGo results.
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional, List, Dict, AsyncGenerator
from uuid import UUID
from datetime import datetime, timezone
import json
import logging
import time
import httpx
from bs4 import BeautifulSoup
import urllib.parse

from app.database import get_db
from app.models.user import User
from app.models.contact import Contact, OSINTData, ContactDocument
from app.models.meeting import Meeting, MeetingParticipant, MeetingAnalysis, MeetingDocument
from app.models.chatbot import ContactChatSession
from app.core.security import verify_token
from app.core.config import settings
from app.services.ai_usage import (
    current_usage_module,
    enforce_ai_budget,
    openrouter_usage_payload,
    record_openrouter_usage,
    set_usage_context,
)
from app.services.contact_access import fetch_accessible_contact

logger = logging.getLogger(__name__)
router = APIRouter()

_CONTEXT_MAX = 10000  # profile + meetings + web search results

# ---------------------------------------------------------------------------
# Web search via DuckDuckGo HTML endpoint (no API key required)
# ---------------------------------------------------------------------------

_DDG_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120 Safari/537.36",
    "Accept-Language": "it-IT,it;q=0.9,en;q=0.8",
}

async def _ddg_search(query: str, max_results: int = 6) -> list[dict]:
    """
    Fetch DuckDuckGo HTML results for a query.
    Returns list of {"title": str, "snippet": str, "url": str}.
    """
    try:
        encoded = urllib.parse.quote_plus(query)
        url = f"https://html.duckduckgo.com/html/?q={encoded}"
        async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=8.0, read=15.0, write=5.0, pool=5.0)) as client:
            r = await client.get(url, headers=_DDG_HEADERS)
            if r.status_code != 200:
                return []
            soup = BeautifulSoup(r.text, "html.parser")
            results = []
            for item in soup.select(".result")[:max_results]:
                title_el   = item.select_one(".result__a")
                snippet_el = item.select_one(".result__snippet")
                url_el     = item.select_one(".result__url")
                if not title_el:
                    continue
                href = title_el.get("href", "")
                # DDG wraps URLs; extract the real one
                if "uddg=" in href:
                    import re
                    m = re.search(r"uddg=([^&]+)", href)
                    if m:
                        href = urllib.parse.unquote(m.group(1))
                results.append({
                    "title":   title_el.get_text(strip=True),
                    "snippet": snippet_el.get_text(strip=True) if snippet_el else "",
                    "url":     href or (url_el.get_text(strip=True) if url_el else ""),
                })
            return results
    except Exception as e:
        logger.warning("_ddg_search query=%r failed: %s", query, e)
        return []


async def _fetch_web_context(
    name: str,
    extra_hints: list[str] = None,
    contact_profile: dict = None,
) -> tuple[str, list[dict], dict]:
    """
    Deep OSINT web research (investigative queries, Wikipedia, SpiderFoot, Tavily, article fetch).
    Returns (formatted_context_block, sources_list, extras).
    """
    from app.services.osint_research_service import fetch_osint_web_context
    return await fetch_osint_web_context(name, extra_hints=extra_hints, contact_profile=contact_profile)

# ---------------------------------------------------------------------------
# System prompts
# ---------------------------------------------------------------------------

_SYS_LANG = "LINGUA: Rispondi ESCLUSIVAMENTE in italiano.\n\n"

_SYS_CITATION_RULES = """
REGOLE OBBLIGATORIE — LEGGI PRIMA DI RISPONDERE:

FONTI: Hai ricevuto due tipi di dati:
  A) DATI INTERNI (profilo, riunioni, documenti) — numerati come [Fonte N]
  B) RISULTATI RICERCA WEB — elencati con titolo, snippet e URL

USA ENTRAMBI. I risultati web contengono informazioni reali trovate online: leggili attentamente e
incorporali nel report. Non ignorare i dati web perché "non li conosci" — sono stati appena recuperati.

CITAZIONI [N]:
  • Ogni fatto deve avere [N] inline.
  • Per dati interni: usa i numeri [Fonte N] già assegnati.
  • Per dati web: assegna nuovi numeri partendo dall'ultimo interno + 1.
  • Cita URL reali e completi nella sezione ## Fonti.

SEZIONE FONTI — OBBLIGATORIA a fine report:
## Fonti
[1] Descrizione — URL o percorso interno
[2] ...

PRECISIONE: date gg/mm/aaaa quando note; "data n.v." se non verificata.
NO INVENZIONI: se mancano dati su una sezione, scrivi esattamente cosa manca e perché.
NON scrivere "non ci sono dati" su sezioni per cui hai risultati web — usali.
LUNGHEZZA: almeno 1200 parole, intestazioni ## e elenchi puntati.
"""

_SYS_PERCORSO = (
    _SYS_LANG
    + "Sei un analista OSINT esperto in profilazione biografica.\n\n"
    + "HAI A DISPOSIZIONE: dati interni del profilo + risultati live da ricerca web.\n"
    + "USALI TUTTI. I risultati web sono reali e appena recuperati — non ignorarli.\n\n"
    + "STRUTTURA:\n"
    + "## Dati anagrafici e origini\n"
    + "## Formazione accademica (ordine cronologico: istituzione, periodo, titolo)\n"
    + "## Carriera professionale (ogni ruolo con: azienda, periodo, mansioni, risultati)\n"
    + "## Incarichi pubblici e istituzionali\n"
    + "## Presenza pubblica: interviste, citazioni in media, conferenze, pubblicazioni\n"
    + "## Fonti\n\n"
    + "Per ogni ruolo cerca nei risultati web eventuali articoli, interviste, profili LinkedIn."
    + _SYS_CITATION_RULES
)

_SYS_RELAZIONI = (
    _SYS_LANG
    + "Sei un analista OSINT esperto in mapping relazionale.\n\n"
    + "HAI A DISPOSIZIONE: dati interni + risultati live da ricerca web. USALI TUTTI.\n\n"
    + "STRUTTURA:\n"
    + "## Relazioni professionali e di lavoro\n"
    + "## Relazioni politiche e istituzionali\n"
    + "## Relazioni industriali e imprenditoriali\n"
    + "## Relazioni internazionali\n"
    + "## Relazioni emerse dalle riunioni interne\n"
    + "## Fonti\n\n"
    + "Per ogni persona: nome completo, ruolo, ente, natura rapporto, tematiche, data, fonte."
    + _SYS_CITATION_RULES
)

_SYS_OPERAZIONI = (
    _SYS_LANG
    + "Sei un analista OSINT esperto in analisi patrimoniale e finanziaria.\n\n"
    + "HAI A DISPOSIZIONE: dati interni + risultati live da ricerca web. USALI TUTTI.\n\n"
    + "STRUTTURA:\n"
    + "## Partecipazioni societarie (società, quota %, ruolo, periodo, registro)\n"
    + "## Investimenti e operazioni finanziarie documentate\n"
    + "## Asset e beni (immobili, veicoli, altri beni registrati)\n"
    + "## Cariche in CdA, fondazioni, associazioni\n"
    + "## Cessioni e disinvestimenti\n"
    + "## Contratti e appalti pubblici collegati\n"
    + "## Fonti\n\n"
    + "Includi: date, importi quando documentati, controparti, registri (CCIAA, catasto)."
    + _SYS_CITATION_RULES
)

_SYS_ALTRO = (
    _SYS_LANG
    + "Sei un analista OSINT esperto in profilazione da fonti aperte.\n\n"
    + "HAI A DISPOSIZIONE: dati interni + risultati LIVE da ricerca web appena eseguita.\n"
    + "I risultati web includono profili social, blog, forum, articoli — LEGGILI e USALI.\n"
    + "Non scrivere 'non ci sono dati pubblici' su hobby/social se hai risultati web.\n\n"
    + "STRUTTURA:\n"
    + "## Residenza e zone abituali\n"
    + "## Hobby, sport, interessi e stile di vita (usa i risultati web!)\n"
    + "## Presenze pubbliche: eventi, conferenze, apparizioni documentate\n"
    + "## Profili social e attività online (cerca nei risultati web Instagram, LinkedIn, ecc.)\n"
    + "## Contatti personali e familiari noti\n"
    + "## Controversie, notizie negative, procedimenti\n"
    + "## Curiosità e informazioni residue\n"
    + "## Fonti\n\n"
    + "IMPORTANTE: Ogni sezione deve usare i dati web recuperati, non solo i dati interni."
    + _SYS_CITATION_RULES
)

_SYS_FREE = (
    _SYS_LANG
    + "Sei un analista OSINT esperto. Hai dati interni + risultati web live.\n"
    + "Rispondi usando ENTRAMBE le fonti con citazioni [N]. "
    + "Aggiungi ## Fonti a fine risposta per domande fattuali.\n"
    + "Non inventare fatti. Se incerti: '⚠ Non confermato'.\n"
    + "Se la domanda è vaga: UNA domanda di chiarimento.\n"
    + "Quando utile: concludi con UNA domanda '→'."
)

_SYS_MAP = {
    "percorso": _SYS_PERCORSO,
    "relazioni": _SYS_RELAZIONI,
    "operazioni": _SYS_OPERAZIONI,
    "altro": _SYS_ALTRO,
    "free": _SYS_FREE,
}

_PRESET_MSG_TPL = {
    "percorso": (
        "Genera un report biografico completo e verificato su {name}. "
        "Includi: origini, formazione accademica con istituzione e anni, ogni ruolo professionale "
        "in ordine cronologico con date precise, incarichi pubblici, interviste e articoli dove è citato. "
        "Per ogni step approfondisci cosa ha fatto concretamente. "
        "Cita ogni fatto con [N] e concludi con ## Fonti includendo URL reali."
    ),
    "relazioni": (
        "Genera una mappa relazionale completa e verificata di {name}. "
        "Per ogni persona nota elenca: nome completo, ruolo/titolo, ente/partito/azienda, "
        "natura del rapporto, tematiche trattate, data/contesto dell'interazione. "
        "Focus su relazioni politiche, governative, istituzionali, industriali e internazionali. "
        "Cita ogni relazione con [N] e concludi con ## Fonti includendo URL reali."
    ),
    "operazioni": (
        "Genera un report patrimoniale e finanziario completo su {name}. "
        "Includi: partecipazioni societarie con quote e date, investimenti documentati, "
        "asset registrati (immobili, veicoli, imbarcazioni), cariche in CdA e fondazioni, "
        "cessioni e disinvestimenti, eventuali contratti pubblici. "
        "Cita ogni dato con [N] indicando il registro di provenienza. Concludi con ## Fonti con URL."
    ),
    "altro": (
        "Genera un profilo 360° completo su {name} basato su fonti aperte. "
        "Includi: residenza e zone abituali, abitudini di vita documentate, presenze pubbliche ricorrenti, "
        "attività social, contatti personali e familiari noti, eventuali controversie o procedimenti, "
        "tutto ciò che contribuisce a un'immagine completa della persona al di fuori della sfera professionale. "
        "Cita ogni fatto con [N] e concludi con ## Fonti includendo URL reali."
    ),
}

_SYS_SUMMARIZE = (
    "Estrai un riepilogo compatto. Max 150 parole:\n"
    "ARGOMENTI: [argomenti principali]\n"
    "DECISIONI: [conclusioni chiave]\n"
    "APERTI: [domande irrisolte]\n"
    "Solo fatti verificati."
)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class DocxRequest(BaseModel):
    content: str          # markdown text from AI response
    report_title: str = "Report"
    contact_name: str = "Persona"


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: Optional[str] = None
    preset: Optional[str] = None
    history: Optional[List[ChatMessage]] = []
    session_context: Optional[List[str]] = []


class SaveSessionRequest(BaseModel):
    session_id: Optional[str] = None
    title: Optional[str] = None
    summary: Optional[str] = None
    messages: List[ChatMessage] = []
    turn_count: int = 0
    ended: bool = False


class SummarizeRequest(BaseModel):
    history: List[ChatMessage]


# ---------------------------------------------------------------------------
# Context builder — numbered sources with internal paths
# ---------------------------------------------------------------------------

def _clean(s) -> str:
    return str(s).strip() if s else ""


def _openrouter_models() -> List[str]:
    """Standard models for chat/summarization."""
    from app.services.meeting_analysis_service import _openrouter_models as _base
    return _base()


def _osint_report_models() -> List[str]:
    """
    Model list for OSINT preset reports.
    Prefers perplexity/sonar (real-time web search built in).
    Falls back to OPENROUTER_MODEL_CANDIDATES if not configured.
    """
    raw = _clean(getattr(settings, "OSINT_REPORT_MODEL_CANDIDATES", ""))
    if raw:
        return [m.strip() for m in raw.split(",") if m.strip()]
    return _openrouter_models()


async def _build_contact_context(db: AsyncSession, contact_id: str) -> tuple[str, str, str]:
    """
    Build context + numbered source list.
    Returns (context_text, contact_name, sources_block).
    Pulls: full profile_data, OSINT, contact documents, all meetings with
    transcription_summary, ai_summary, full MeetingAnalysis, meeting documents.
    """
    try:
        cid = UUID(contact_id)
    except Exception:
        return "", "Persona", ""

    contact = await db.get(Contact, cid)
    if not contact:
        return "", "Persona", ""

    name_parts = [contact.first_name or "", contact.last_name or ""]
    name = " ".join(p for p in name_parts if p).strip() or "Persona"

    sources: list[dict] = []
    sn = 1

    def add_source(label: str, url: str) -> int:
        nonlocal sn
        sources.append({"num": sn, "label": label, "url": url})
        n = sn; sn += 1
        return n

    def _txt(v, maxlen: int = 300) -> str:
        return str(v).strip()[:maxlen] if v else ""

    def _list(items, maxlen: int = 8) -> str:
        return ", ".join(str(x) for x in (items or [])[:maxlen] if x)

    profile_src = add_source(f"Profilo interno: {name}", f"/contacts/{contact_id}")
    lines: list[str] = [f"SOGGETTO: {name} [Fonte {profile_src}]"]

    # ── Basic contact fields ──────────────────────────────────────────────────
    if contact.phone:       lines.append(f"Telefono: {contact.phone} [Fonte {profile_src}]")
    if contact.email:       lines.append(f"Email: {contact.email} [Fonte {profile_src}]")
    if contact.address:     lines.append(f"Indirizzo: {contact.address} [Fonte {profile_src}]")
    if contact.birth_date:  lines.append(f"Data di nascita: {contact.birth_date} [Fonte {profile_src}]")
    if contact.birth_place: lines.append(f"Luogo di nascita: {contact.birth_place} [Fonte {profile_src}]")
    if contact.notes:       lines.append(f"Note: {_txt(contact.notes, 400)} [Fonte {profile_src}]")

    pd = contact.profile_data or {}

    # ── Demographic ───────────────────────────────────────────────────────────
    demo = pd.get("profilo_demografico") or {}
    ms = demo.get("marital_status") or getattr(contact, "marital_status", None)
    if ms: lines.append(f"Stato civile: {ms} [Fonte {profile_src}]")

    # citizenship, tax code, passport
    dp = pd.get("dati_personali") or {}
    for k, label in [("citizenship","Cittadinanza"),("tax_code","Codice fiscale"),("birth_place","Luogo nascita")]:
        v = dp.get(k) or getattr(contact, k, None)
        if v: lines.append(f"{label}: {v} [Fonte {profile_src}]")

    # ── Work experiences ──────────────────────────────────────────────────────
    work = pd.get("work_experiences") or []
    if work:
        lines.append("\nESPERIENZE LAVORATIVE:")
        for w in work[:12]:
            if not isinstance(w, dict): continue
            parts = [w.get("company",""), w.get("position","")]
            if w.get("start_date") or w.get("end_date"):
                parts.append(f"({w.get('start_date','?')}–{w.get('end_date','oggi')})")
            if w.get("responsibilities"):
                parts.append(f"Resp: {_txt(w['responsibilities'], 200)}")
            if any(parts):
                lines.append(f"  • {' | '.join(p for p in parts if p)} [Fonte {profile_src}]")

    # ── Education ─────────────────────────────────────────────────────────────
    edu = pd.get("education") or []
    if edu:
        lines.append("\nFORMAZIONE:")
        for e in edu[:10]:
            if not isinstance(e, dict): continue
            parts = [e.get("institution",""), e.get("course","")]
            if e.get("start_date") or e.get("end_date"):
                parts.append(f"({e.get('start_date','?')}–{e.get('end_date','?')})")
            if e.get("grade"): parts.append(f"Voto: {e['grade']}")
            if any(parts):
                lines.append(f"  • {' | '.join(p for p in parts if p)} [Fonte {profile_src}]")

    # ── Certifications ────────────────────────────────────────────────────────
    certs = pd.get("certifications") or []
    for c in certs[:6]:
        if isinstance(c, dict):
            parts = [c.get("name",""), c.get("issuer",""), c.get("issue_date","")]
            lines.append(f"  Cert: {' | '.join(p for p in parts if p)} [Fonte {profile_src}]")

    # ── Political appointments ────────────────────────────────────────────────
    pol = pd.get("political_appointments") or []
    if pol:
        lines.append("\nINCARI POLITICI/ISTITUZIONALI:")
        for p in pol[:10]:
            if not isinstance(p, dict): continue
            parts = [p.get("role",""), p.get("organization",""), p.get("period",""), _txt(p.get("description",""), 150)]
            lines.append(f"  • {' | '.join(p2 for p2 in parts if p2)} [Fonte {profile_src}]")

    # ── Skills & competencies ─────────────────────────────────────────────────
    for key, label in [("skills","Competenze"),("skills_technical","Competenze tecniche"),("skills_transversal","Competenze trasversali")]:
        items = pd.get(key) or []
        if items: lines.append(f"{label}: {_list(items, 12)} [Fonte {profile_src}]")

    # ── Behavioral / psychological profile ───────────────────────────────────
    pbi = pd.get("personal_behavioral_identity") or {}
    if pbi:
        lines.append("\nPROFILO COMPORTAMENTALE:")
        for k, label in [("personality_traits","Tratti"), ("values","Valori"),
                         ("communication_style","Comunicazione"), ("decision_making","Decisioni"),
                         ("conflict_style","Conflitti")]:
            v = pbi.get(k)
            if v:
                val = _list(v, 8) if isinstance(v, list) else _txt(v, 150)
                lines.append(f"  {label}: {val} [Fonte {profile_src}]")

    # ── Motivations & goals ───────────────────────────────────────────────────
    mg = pd.get("motivations_goals") or {}
    if mg:
        for k, label in [("drivers","Driver"), ("short_term","Obiettivi breve"), ("long_term","Obiettivi lungo"), ("aspirations","Aspirazioni")]:
            items = mg.get(k) or []
            if items: lines.append(f"{label}: {_list(items)} [Fonte {profile_src}]")

    # ── Emotions & wellbeing ──────────────────────────────────────────────────
    ew = pd.get("emotions_wellbeing") or {}
    if ew.get("emotional_state"): lines.append(f"Stato emotivo: {_txt(ew['emotional_state'], 150)} [Fonte {profile_src}]")
    if ew.get("stress_triggers"):  lines.append(f"Trigger stress: {_list(ew['stress_triggers'])} [Fonte {profile_src}]")

    # ── Habits & lifestyle ────────────────────────────────────────────────────
    habits = pd.get("habits") or {}
    if habits.get("daily_routine"): lines.append(f"Routine: {_txt(habits['daily_routine'], 200)} [Fonte {profile_src}]")
    if habits.get("lifestyle"):     lines.append(f"Stile di vita: {_list(habits['lifestyle'])} [Fonte {profile_src}]")

    hobbies = pd.get("hobbies") or []
    interests = pd.get("interests_passions") or []
    hobbies_text = pd.get("hobbies_interests_text") or ""
    if hobbies or interests: lines.append(f"Hobby/interessi: {_list(hobbies + interests, 15)} [Fonte {profile_src}]")
    if hobbies_text: lines.append(f"Interessi (testo): {_txt(hobbies_text, 300)} [Fonte {profile_src}]")

    # ── Relationships & network ───────────────────────────────────────────────
    rels = pd.get("relationships") or {}
    for cat in ("family","professional","friends"):
        items = rels.get(cat) or []
        if items: lines.append(f"Relazioni {cat}: {_list(items)} [Fonte {profile_src}]")

    # ── Geographic ────────────────────────────────────────────────────────────
    geo = pd.get("geographic_data") or {}
    geo_str = ", ".join(x for x in [geo.get("city",""), geo.get("region",""), geo.get("country",""), geo.get("neighborhood","")] if x)
    if geo_str: lines.append(f"Zona di residenza: {geo_str} [Fonte {profile_src}]")

    prev_addr = pd.get("previous_addresses") or []
    for a in prev_addr[:3]:
        if isinstance(a, dict):
            lines.append(f"  Ex residenza: {a.get('city','')} {a.get('country','')} ({a.get('from_date','')}-{a.get('to_date','')}) [Fonte {profile_src}]")

    # ── Social media ──────────────────────────────────────────────────────────
    social = pd.get("social_media") or pd.get("digital_identity") or {}
    if social:
        lines.append("Social/web: " + "; ".join(f"{k}: {v}" for k, v in social.items() if v) + f" [Fonte {profile_src}]")

    # ── Personal finances ─────────────────────────────────────────────────────
    pf = pd.get("personal_finances") or {}
    fin_parts = []
    if pf.get("income_range"):        fin_parts.append(f"reddito: {pf['income_range']}")
    if pf.get("financial_stress"):    fin_parts.append(f"stress fin.: {pf['financial_stress']}")
    if pf.get("investment_interests"):fin_parts.append(f"investimenti: {_list(pf['investment_interests'], 5)}")
    if fin_parts: lines.append(f"Profilo finanziario: {'; '.join(fin_parts)} [Fonte {profile_src}]")

    # ── Negative habits / risks ───────────────────────────────────────────────
    neg = pd.get("negative_habits") or []
    if neg: lines.append(f"Abitudini negative: {_list(neg)} [Fonte {profile_src}]")
    risks = pd.get("risks_weaknesses") or []
    if risks: lines.append(f"Rischi/debolezze: {_list(risks)} [Fonte {profile_src}]")
    strengths = pd.get("strengths_skills") or []
    if strengths: lines.append(f"Punti di forza: {_list(strengths)} [Fonte {profile_src}]")

    # ── Opinions & insights ───────────────────────────────────────────────────
    opinions = pd.get("opinions_positions") or []
    if opinions: lines.append(f"Opinioni/posizioni: {_list(opinions, 6)} [Fonte {profile_src}]")
    insights = pd.get("insights_notes") or []
    if insights: lines.append(f"Insight: {_list(insights, 6)} [Fonte {profile_src}]")

    # ── Strategic intelligence (AI-extracted) ────────────────────────────────
    si = pd.get("strategic_intelligence") or {}
    if si:
        for k, label in [("cosa_vuole","Cosa vuole"), ("cosa_teme","Cosa teme"),
                         ("leve_efficaci","Leve efficaci"), ("da_evitare","Da evitare")]:
            items = si.get(k) or []
            if items: lines.append(f"Intel — {label}: {_list(items)} [Fonte {profile_src}]")

    # ── Behavioral analysis ───────────────────────────────────────────────────
    ab = pd.get("analisi_comportamentale") or {}
    if ab:
        lines.append("Analisi comportamentale:")
        for k in ("mente","comunicazione","emozioni","relazioni","motivazioni","punti_di_forza","attenzioni","comportamento"):
            v = ab.get(k)
            if v: lines.append(f"  {k}: {_txt(v, 200)} [Fonte {profile_src}]")

    # ── Active alerts ─────────────────────────────────────────────────────────
    alerts = pd.get("active_alerts") or []
    for a in alerts[:3]:
        if isinstance(a, dict) and a.get("text"):
            lines.append(f"Alert ({a.get('level','?')}): {_txt(a['text'], 150)} [Fonte {profile_src}]")

    # ── AI summary ────────────────────────────────────────────────────────────
    if pd.get("ai_summary"):
        lines.append(f"\nSINTESI AI PROFILO: {_txt(pd['ai_summary'], 600)} [Fonte {profile_src}]")

    # ── OSINT data ────────────────────────────────────────────────────────────
    try:
        osint_q = await db.execute(select(OSINTData).where(OSINTData.contact_id == cid).limit(1))
        osint = osint_q.scalar_one_or_none()
        if osint and osint.data:
            osint_text = (osint.data.get("summary") or osint.data.get("report") or
                          osint.data.get("text") or "")[:600]
            if osint_text:
                osrc = add_source("Dati OSINT interni", f"/contacts/{contact_id}")
                lines.append(f"\nDATI OSINT: {osint_text} [Fonte {osrc}]")
    except Exception as e:
        logger.debug("contact_chat: osint lookup failed: %s", e)

    # ── Contact documents ─────────────────────────────────────────────────────
    try:
        docs_q = await db.execute(
            select(ContactDocument).where(ContactDocument.contact_id == cid).limit(20)
        )
        docs = docs_q.scalars().all()
        if docs:
            lines.append("\nDOCUMENTI DEL CONTATTO:")
            for d in docs:
                doc_title = d.title or d.file_name or "documento"
                dsrc = add_source(f"Doc contatto: {doc_title}", f"/contacts/{contact_id}")
                analysis = ""
                if d.analysis_data and isinstance(d.analysis_data, dict):
                    analysis = (_txt(d.analysis_data.get("summary") or
                                     d.analysis_data.get("text") or
                                     d.analysis_data.get("content") or "", 300))
                lines.append(f"  • [{doc_title}]{(': ' + analysis) if analysis else ''} [Fonte {dsrc}]")
    except Exception as e:
        logger.debug("contact_chat: contact docs lookup failed: %s", e)

    # ── Meetings ──────────────────────────────────────────────────────────────
    try:
        mp_q = await db.execute(
            select(MeetingParticipant).where(MeetingParticipant.contact_id == cid)
        )
        mp_rows = mp_q.scalars().all()
        # Sort by meeting id to process deterministically; limit to 15
        meeting_ids = [r.meeting_id for r in mp_rows][:15]
        participation_map = {r.meeting_id: r for r in mp_rows}

        if meeting_ids:
            lines.append("\nRIUNIONI PARTECIPATE:")
            for mid in meeting_ids:
                meeting = await db.get(Meeting, mid)
                if not meeting:
                    continue

                date_str = str(meeting.start_time)[:10] if meeting.start_time else "data n.d."
                m_src = add_source(
                    f"Riunione: {meeting.title or 'Senza titolo'} ({date_str})",
                    f"/meetings/{mid}"
                )
                lines.append(f"\n  ── {date_str}: {meeting.title or '?'} [Fonte {m_src}]")

                if meeting.main_topic:
                    lines.append(f"    Topic principale: {meeting.main_topic} [Fonte {m_src}]")

                # Meeting-level summaries (stored directly on Meeting row)
                if meeting.transcription_summary:
                    lines.append(f"    Sintesi trascrizione: {_txt(meeting.transcription_summary, 500)} [Fonte {m_src}]")
                if meeting.ai_summary:
                    lines.append(f"    Sintesi AI riunione: {_txt(meeting.ai_summary, 500)} [Fonte {m_src}]")
                if meeting.description and not meeting.transcription_summary and not meeting.ai_summary:
                    lines.append(f"    Note: {_txt(meeting.description, 300)} [Fonte {m_src}]")

                # Participant-specific data (voice/behavioral analysis per speaker)
                part = participation_map.get(mid)
                if part and part.participation_data and isinstance(part.participation_data, dict):
                    pd_data = part.participation_data
                    for k, label in [("summary","Analisi partecipazione"), ("notes","Note"), ("sentiment","Sentiment")]:
                        v = pd_data.get(k)
                        if v: lines.append(f"    {label}: {_txt(v, 200)} [Fonte {m_src}]")

                # MeetingAnalysis — full structured analysis
                ana_q = await db.execute(
                    select(MeetingAnalysis)
                    .where(MeetingAnalysis.meeting_id == mid)
                    .order_by(MeetingAnalysis.created_at.desc())
                    .limit(1)
                )
                ana = ana_q.scalar_one_or_none()
                if ana and isinstance(ana.data, dict):
                    d = ana.data

                    # main_details
                    main = d.get("main_details") or {}
                    if main.get("short_summary") and not meeting.transcription_summary:
                        lines.append(f"    Analisi sintesi: {_txt(main['short_summary'], 400)} [Fonte {m_src}]")
                    topics = main.get("topics") or main.get("topic_tags") or []
                    if topics:
                        lines.append(f"    Argomenti: {_list(topics, 10)} [Fonte {m_src}]")
                    keywords = main.get("keywords") or []
                    if keywords:
                        lines.append(f"    Keywords: {_list(keywords, 10)} [Fonte {m_src}]")

                    # decisions & actions
                    decisions = d.get("decisions_actions") or []
                    for dec in (decisions[:5] if isinstance(decisions, list) else []):
                        if isinstance(dec, dict) and dec.get("what"):
                            who = f" (resp: {dec['who']})" if dec.get("who") else ""
                            when = f" [scad: {dec['when']}]" if dec.get("when") else ""
                            lines.append(f"    Decisione: {_txt(dec['what'], 200)}{who}{when} [Fonte {m_src}]")

                    # sentiment
                    sent = d.get("sentiment") or d.get("sentiment_distribution") or {}
                    if sent and isinstance(sent, dict):
                        pos = sent.get("positivo") or sent.get("positive")
                        neg = sent.get("negativo") or sent.get("negative")
                        if pos is not None or neg is not None:
                            lines.append(f"    Sentiment: pos={pos}% neg={neg}% [Fonte {m_src}]")

                    # per-person analysis — both contact-specific and all speakers
                    per_person = d.get("per_person") or []
                    for pp in (per_person if isinstance(per_person, list) else []):
                        if not isinstance(pp, dict): continue
                        pp_name = pp.get("name") or pp.get("speaker") or ""
                        # include if this is the target contact or a known participant
                        relevant = (name.lower() in pp_name.lower() or
                                    pp_name.lower() in name.lower() or
                                    bool(pp_name))  # include all speakers for context
                        if relevant and pp_name:
                            pp_parts = []
                            for k in ("notes","summary","sentiment","psychology","behavior","role","talking_points"):
                                v = pp.get(k)
                                if v: pp_parts.append(f"{k}: {_txt(v, 150)}")
                            if pp_parts:
                                label = "★" if (name.lower() in pp_name.lower()) else " "
                                lines.append(f"    {label}Speaker {pp_name}: {' | '.join(pp_parts)} [Fonte {m_src}]")

                    # psychology / bias analysis
                    psych = d.get("psychology") or d.get("psychological_analysis") or {}
                    if psych and isinstance(psych, dict):
                        for k in ("manipulation_techniques","bias","dominant_emotions"):
                            v = psych.get(k)
                            if v:
                                val = _list(v, 5) if isinstance(v, list) else _txt(v, 150)
                                lines.append(f"    Psicologia-{k}: {val} [Fonte {m_src}]")

                # Meeting documents
                try:
                    mdocs_q = await db.execute(
                        select(MeetingDocument).where(MeetingDocument.meeting_id == mid)
                    )
                    mdocs = mdocs_q.scalars().all()
                    for md in mdocs:
                        md_title = md.file_name or "documento riunione"
                        md_src = add_source(f"Doc riunione {date_str}: {md_title}", f"/meetings/{mid}")
                        md_analysis = ""
                        if md.analysis_data and isinstance(md.analysis_data, dict):
                            md_analysis = _txt(
                                md.analysis_data.get("summary") or
                                md.analysis_data.get("text") or
                                md.analysis_data.get("content") or "", 250)
                        lines.append(f"    Doc allegato: [{md_title}]{(': ' + md_analysis) if md_analysis else ''} [Fonte {md_src}]")
                except Exception as e:
                    logger.debug("contact_chat: meeting docs lookup failed meeting=%s: %s", mid, e)

    except Exception as e:
        logger.debug("contact_chat: meetings lookup failed: %s", e)

    # ── Build sources block ───────────────────────────────────────────────────
    sources_lines = ["FONTI INTERNE DISPONIBILI (usa questi numeri per le citazioni [N]):"]
    for s in sources:
        sources_lines.append(f"[{s['num']}] {s['label']} — {s['url']}")
    sources_lines.append(
        f"\nPer fatti da conoscenza esterna (Wikipedia, giornali, atti pubblici, registri), "
        f"aggiungi nuove fonti numerate a partire da [{sn}] con URL reali e verificabili."
    )
    sources_block = "\n".join(sources_lines)

    context = "\n".join(lines)
    if len(context) > _CONTEXT_MAX:
        context = context[:_CONTEXT_MAX] + "\n[contesto troncato per limite token]"

    return context, name, sources_block


# ---------------------------------------------------------------------------
# SSE streaming helpers
# ---------------------------------------------------------------------------

def _sse_text(text: str) -> str:
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]}) + "\n\n"


def _sse_done() -> str:
    return "data: [DONE]\n\n"


async def _stream_ai(
    messages: list,
    max_tokens: int = 2000,
    models: List[str] = None,
    usage_user_id: Optional[str] = None,
    usage_module: Optional[str] = None,
) -> AsyncGenerator[str, None]:
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        yield _sse_text("AI non configurata (OPENROUTER_API_KEY mancante).")
        yield _sse_done()
        return

    if not models:
        models = _openrouter_models()
    if not models:
        yield _sse_text("AI non configurata (nessun modello OpenRouter).")
        yield _sse_done()
        return

    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    headers: dict = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "OSINT Contact Advisor",
    }
    site = _clean(getattr(settings, "OPENROUTER_SITE_URL", ""))
    if site:
        headers["HTTP-Referer"] = site

    for model in models:
        logger.info("contact_chat stream model=%s", model)
        try:
            _t0 = time.monotonic()
            usage_data: Optional[dict] = None
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=120, write=10, pool=5)) as client:
                async with client.stream(
                    "POST",
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": messages,
                        "stream": True,
                        "max_tokens": max_tokens,
                        "temperature": 0.1,  # lower = more precise/factual
                        **openrouter_usage_payload(),
                    },
                ) as r:
                    if r.status_code >= 400:
                        body = await r.aread()
                        logger.warning("contact_chat stream %s status=%s body=%s", model, r.status_code, body[:200])
                        continue
                    token_count = 0
                    async for line in r.aiter_lines():
                        if not line:
                            continue
                        if line.startswith("data: "):
                            raw = line[6:]
                            if raw.strip() == "[DONE]":
                                yield _sse_done()
                                logger.info("contact_chat stream done model=%s tokens=%d", model, token_count)
                                await record_openrouter_usage(
                                    model=model,
                                    usage=usage_data,
                                    module=usage_module or "contact_chat",
                                    user_id=usage_user_id,
                                    duration_ms=int((time.monotonic() - _t0) * 1000),
                                )
                                return
                            try:
                                chunk = json.loads(raw)
                                if isinstance(chunk.get("usage"), dict):
                                    usage_data = chunk["usage"]
                                content = chunk.get("choices", [{}])[0].get("delta", {}).get("content", "")
                                if content:
                                    token_count += 1
                                    yield "data: " + raw + "\n\n"
                            except Exception:
                                pass
                    yield _sse_done()
                    await record_openrouter_usage(
                        model=model,
                        usage=usage_data,
                        module=usage_module or "contact_chat",
                        user_id=usage_user_id,
                        duration_ms=int((time.monotonic() - _t0) * 1000),
                    )
                    return
        except httpx.TimeoutException:
            logger.warning("contact_chat stream %s: timeout", model)
        except Exception as e:
            logger.warning("contact_chat stream %s: %s", model, e, exc_info=True)

    logger.error("contact_chat stream: all models failed")
    yield _sse_text("Servizio AI non disponibile al momento. Riprova tra qualche minuto.")
    yield _sse_done()


async def _call_ai_once(messages: list, timeout: int = 60, usage_user_id: Optional[str] = None) -> str:
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return ""
    models = _openrouter_models()
    if not models:
        return ""
    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for model in models:
        try:
            _t0 = time.monotonic()
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=timeout)) as client:
                r = await client.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "max_tokens": 400,
                        "temperature": 0.1,
                        **openrouter_usage_payload(),
                    },
                )
                if r.status_code >= 400:
                    continue
                body = r.json()
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage"),
                    module=current_usage_module() or "contact_chat",
                    user_id=usage_user_id,
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                return (body.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
        except Exception as e:
            logger.warning("contact_chat _call_ai_once %s: %s", model, e)
    return ""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

async def _require_contact_access(db: AsyncSession, contact_id: str, user: User) -> UUID:
    try:
        cid = UUID(contact_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid contact_id")
    await fetch_accessible_contact(db, cid, user)
    return cid


@router.post("/contacts/{contact_id}/chat")
async def contact_chat(
    contact_id: str,
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    import asyncio
    logger.info("contact_chat: contact_id=%s preset=%r", contact_id, body.preset)
    await _require_contact_access(db, contact_id, current_user)
    await enforce_ai_budget(db, current_user)

    preset = body.preset or "free"
    is_preset = preset in _PRESET_MSG_TPL
    # Attribution for downstream AI/web-search calls (Tavily runs inside _fetch_web_context).
    set_usage_context(current_user.id, "osint_report" if is_preset else "contact_chat")

    # Build internal context (always), then web search (preset reports only)
    context, contact_name, sources_block = await _build_contact_context(db, contact_id)
    if is_preset:
        web_text, web_sources, _web_extras = await _fetch_web_context(contact_name)
    else:
        web_text, web_sources = "", []

    user_msg = _clean(body.message)
    if is_preset and not user_msg:
        user_msg = _PRESET_MSG_TPL[preset].format(name=contact_name)
    if not user_msg:
        raise HTTPException(status_code=400, detail="message required")

    system_base = _SYS_MAP.get(preset, _SYS_FREE)
    session_ctx = [s[:600] for s in (body.session_context or [])[:3] if s] if not body.preset else []

    # Build numbered sources block merging internal + web
    # internal sources are already numbered in sources_block
    # count internal sources by counting lines starting with [N]
    import re as _re
    internal_count = len(_re.findall(r'^\[\d+\]', sources_block, _re.MULTILINE))
    web_src_lines = []
    for i, ws in enumerate(web_sources, start=internal_count + 1):
        url = ws.get("url", "")
        label = ws.get("label", "Risultato web")
        web_src_lines.append(f"[{i}] {label} — {url}")

    sys_parts = [system_base]
    if context:
        sys_parts.append("\n\nDATA DI PROFILO INTERNO:\n" + context)
    if sources_block:
        sys_parts.append("\n\n" + sources_block)
    if web_text:
        sys_parts.append("\n\n" + web_text)
    if web_src_lines:
        sys_parts.append(
            "\n\nFONTI WEB (assegna questi numeri nelle citazioni e nella sezione ## Fonti):\n"
            + "\n".join(web_src_lines)
        )
    if session_ctx:
        sys_parts.append("\n\nCONTESTO SESSIONI PRECEDENTI:\n" + "\n".join(
            f"[Sessione -{i}]: {s}" for i, s in enumerate(session_ctx, 1)
        ))
    sys = "".join(sys_parts)

    messages: list = [{"role": "system", "content": sys}]
    for h in (body.history or [])[-12:]:
        if h.role in ("user", "assistant"):
            messages.append({"role": h.role, "content": h.content[:2000]})
    messages.append({"role": "user", "content": user_msg})

    max_tokens = 4500 if is_preset else 2000
    # Use OSINT-optimised model list (perplexity/sonar first) for preset reports
    model_list = _osint_report_models() if is_preset else _openrouter_models()
    logger.info("contact_chat: models=%s web_results=%d", model_list[:1], len(web_sources))

    return StreamingResponse(
        _stream_ai(
            messages,
            max_tokens=max_tokens,
            models=model_list,
            usage_user_id=str(current_user.id),
            usage_module="osint_report" if is_preset else "contact_chat",
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/contacts/{contact_id}/summarize-session")
async def summarize_contact_session(
    contact_id: str,
    body: SummarizeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await _require_contact_access(db, contact_id, current_user)
    if not body.history:
        return {"summary": ""}
    transcript_parts = []
    total = 0
    for m in body.history:
        line = f"{m.role.upper()}: {m.content}"
        if total + len(line) > 6000:
            break
        transcript_parts.append(line)
        total += len(line)
    prompt = f"TRASCRIZIONE:\n{chr(10).join(transcript_parts)}\n\nProduci il riepilogo."
    messages = [{"role": "system", "content": _SYS_SUMMARIZE}, {"role": "user", "content": prompt}]
    return {"summary": await _call_ai_once(messages, timeout=60, usage_user_id=str(current_user.id)) or ""}


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------

def _session_dict(s: ContactChatSession) -> Dict:
    return {
        "id": str(s.id),
        "contact_id": str(s.contact_id),
        "title": s.title or "",
        "summary": s.summary or "",
        "messages": s.messages or [],
        "turn_count": s.turn_count or 0,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "ended_at": s.ended_at.isoformat() if s.ended_at else None,
    }


@router.get("/contacts/{contact_id}/chat-sessions")
async def list_contact_sessions(
    contact_id: str,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    cid = await _require_contact_access(db, contact_id, current_user)
    q = await db.execute(
        select(ContactChatSession)
        .where(ContactChatSession.contact_id == cid, ContactChatSession.user_id == current_user.id)
        .order_by(ContactChatSession.created_at.desc())
        .limit(max(1, min(limit, 50)))
    )
    return [_session_dict(s) for s in q.scalars().all()]


@router.post("/contacts/{contact_id}/chat-sessions")
async def save_contact_session(
    contact_id: str,
    body: SaveSessionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    cid = await _require_contact_access(db, contact_id, current_user)

    messages_json = [{"role": m.role, "content": m.content} for m in body.messages]
    turns = body.turn_count or sum(1 for m in body.messages if m.role == "user")

    existing = None
    if body.session_id:
        tag = f"[{body.session_id[:8]}]"
        q = await db.execute(
            select(ContactChatSession).where(
                ContactChatSession.contact_id == cid,
                ContactChatSession.user_id == current_user.id,
                ContactChatSession.title.like(f"{tag}%"),
            ).limit(1)
        )
        existing = q.scalar_one_or_none()

    if existing:
        existing.title = (f"[{body.session_id[:8]}] " if body.session_id else "") + (body.title or existing.title or "")
        existing.summary = body.summary or existing.summary
        existing.messages = messages_json
        existing.turn_count = turns
        if body.ended and not existing.ended_at:
            existing.ended_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(existing)
        return _session_dict(existing)

    session = ContactChatSession(
        contact_id=cid,
        user_id=current_user.id,
        title=(f"[{body.session_id[:8]}] " if body.session_id else "") + (body.title or ""),
        summary=body.summary or None,
        messages=messages_json,
        turn_count=turns,
        ended_at=datetime.now(timezone.utc) if body.ended else None,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return _session_dict(session)


@router.delete("/contacts/{contact_id}/chat-sessions/{session_id}")
async def delete_contact_session(
    contact_id: str,
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await _require_contact_access(db, contact_id, current_user)
    try:
        sid = UUID(session_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid session id")
    q = await db.execute(
        select(ContactChatSession).where(
            ContactChatSession.id == sid,
            ContactChatSession.user_id == current_user.id,
        )
    )
    s = q.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    await db.delete(s)
    await db.commit()
    return {"deleted": True}


# ---------------------------------------------------------------------------
# DOCX generation endpoint — server-side, avoids webpack bundling issues
# ---------------------------------------------------------------------------

def _markdown_to_docx_bytes(content: str, report_title: str, contact_name: str) -> bytes:
    """
    Convert markdown text to DOCX bytes using python-docx.
    Supports: # h1, ## h2, ### h3, - bullets, **bold**, [N] citation superscripts,
    [N] Label — URL source lines in Fonti section.
    """
    from docx import Document as DocxDocument
    from docx.shared import Pt, RGBColor, Inches
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    import re as _re
    import io

    doc = DocxDocument()

    # Page margins
    for section in doc.sections:
        section.left_margin   = Inches(1.0)
        section.right_margin  = Inches(1.0)
        section.top_margin    = Inches(1.0)
        section.bottom_margin = Inches(1.0)

    # Title
    title_para = doc.add_paragraph()
    title_run = title_para.add_run(f"{report_title.upper()} — {contact_name}")
    title_run.bold = True
    title_run.font.size = Pt(20)
    title_run.font.color.rgb = RGBColor(0x1a, 0x1a, 0x1a)
    title_para.alignment = WD_ALIGN_PARAGRAPH.LEFT

    # Date subtitle
    from datetime import date
    date_para = doc.add_paragraph()
    date_run = date_para.add_run(
        f"Documento riservato · Generato il {date.today().strftime('%d/%m/%Y')}"
    )
    date_run.italic = True
    date_run.font.size = Pt(10)
    date_run.font.color.rgb = RGBColor(0x88, 0x88, 0x88)

    doc.add_paragraph()  # spacer

    def _add_runs(para, text: str):
        """Add runs to paragraph, handling **bold** and [N] citation markers."""
        parts = _re.split(r'(\*\*[^*]+\*\*|\[\d+\])', text)
        for part in parts:
            if not part:
                continue
            if part.startswith('**') and part.endswith('**'):
                run = para.add_run(part[2:-2])
                run.bold = True
            elif _re.match(r'^\[\d+\]$', part):
                run = para.add_run(part)
                run.font.size = Pt(7)
                run.font.superscript = True
                run.font.color.rgb = RGBColor(0x63, 0x66, 0xf1)
            else:
                para.add_run(part)

    in_fonti = False
    lines = content.split('\n')

    for line in lines:
        t = line.strip()
        if not t:
            doc.add_paragraph()
            continue

        if t.startswith('# '):
            in_fonti = False
            h = doc.add_heading(t[2:], level=1)
            h.runs[0].font.color.rgb = RGBColor(0x1a, 0x1a, 0x1a)

        elif t.startswith('## '):
            heading_text = t[3:]
            in_fonti = 'font' in heading_text.lower()
            h = doc.add_heading(heading_text, level=2)
            h.runs[0].font.color.rgb = RGBColor(0x1a, 0x56, 0xdb)

        elif t.startswith('### '):
            in_fonti = False
            h = doc.add_heading(t[4:], level=3)
            h.runs[0].font.color.rgb = RGBColor(0x33, 0x33, 0x33)

        elif t.startswith(('- ', '* ', '• ')):
            content_text = _re.sub(r'^[-*•]\s', '', t)
            p = doc.add_paragraph(style='List Bullet')
            _add_runs(p, content_text)

        elif in_fonti and _re.match(r'^\[\d+\]', t):
            # Source line: [N] Label — URL
            bracket_end = t.index(']')
            num = t[:bracket_end + 1]
            rest = t[bracket_end + 2:].strip()
            dash_idx = rest.find(' — ')
            label = rest[:dash_idx].strip() if dash_idx != -1 else rest
            url   = rest[dash_idx + 3:].strip() if dash_idx != -1 else ''

            p = doc.add_paragraph()
            num_run = p.add_run(f"{num} ")
            num_run.bold = True
            num_run.font.color.rgb = RGBColor(0x63, 0x66, 0xf1)

            if label:
                label_run = p.add_run(f"{label}")
                label_run.font.size = Pt(10)

            if url:
                sep_run = p.add_run(" — ")
                sep_run.font.size = Pt(10)
                url_run = p.add_run(url)
                url_run.font.size = Pt(10)
                url_run.font.color.rgb = RGBColor(0x63, 0x66, 0xf1)
                url_run.underline = True

        else:
            p = doc.add_paragraph()
            _add_runs(p, t)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf.read()


@router.post("/contacts/{contact_id}/generate-docx")
async def generate_contact_docx(
    contact_id: str,
    body: DocxRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Generate a DOCX file from markdown report text and return it as a download."""
    import asyncio as _asyncio
    import re as _re

    await _require_contact_access(db, contact_id, current_user)

    if not body.content.strip():
        raise HTTPException(status_code=400, detail="content required")

    safe = lambda s: _re.sub(r'[^\w\s-]', '', s).strip().replace(' ', '_')[:80]
    filename = f"Report_{safe(body.report_title)}_{safe(body.contact_name)}.docx"

    try:
        docx_bytes = await _asyncio.to_thread(
            _markdown_to_docx_bytes,
            body.content,
            body.report_title,
            body.contact_name,
        )
    except Exception as e:
        logger.error("generate_contact_docx: %s", e, exc_info=True)
        raise HTTPException(status_code=500, detail="DOCX generation failed")

    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(docx_bytes)),
        },
    )
