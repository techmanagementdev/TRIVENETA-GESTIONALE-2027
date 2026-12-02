"""
Unified OSINT + meeting enrichment for contact dashboard.

Combines:
  1. Meeting-based profile extraction (contact_extraction_service)
  2. Internal profile/meeting context + live web search
  3. Structured dashboard JSON + full markdown OSINT report
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.config import settings
from app.models.meeting import Meeting, MeetingParticipant, MeetingDocument, MeetingAnalysis
from app.services.contact_extraction_service import (
    extract_contact_profile,
    _HISTORY_DB_LIMIT,
    _safe_json,
    _clean_text,
)
from app.services.ai_usage import openrouter_usage_payload, record_openrouter_usage
from app.utils.datetime_api import datetime_to_api_iso

logger = logging.getLogger(__name__)

_NETWORK_POSITIONS = [
    (18, 20), (82, 18), (14, 78), (85, 80), (50, 6), (80, 50), (50, 92), (6, 50),
]
_NETWORK_PALETTE = ["#3fb27a", "#e3a13e", "#8b6fd6", "#3fb6b1", "#e35d52", "#4f7cf7", "#ec6e3f", "#a78bfa"]

_OSINT_DASHBOARD_SYSTEM = """Sei un analista OSINT/HUMINT senior specializzato in due diligence su persone fisiche.
Rispondi SOLO con JSON valido (no markdown esterno, no ```).
Estrai TUTTI i fatti verificabili da dati interni E ricerca web (Wikipedia, articoli, sentenze).
Non inventare: ma NON lasciare vuoto un campo se la fonte lo contiene — estrai con precisione.
Testi in italiano. Ogni fatto deve poter essere citato con [N]."""

_OSINT_STRUCTURE_PROMPT = """Analizza {contact_name} e produci un profilo OSINT strutturato per dashboard HUMINT.

DATI INTERNI:
{internal_context}

{fonti_block}

{web_context}

Se la ricerca include una sezione SpiderFoot OSINT, integra email, account social, domini affiliati e breach nel profilo.

Restituisci SOLO questo JSON:
{{
  "confidence": "high|medium|low",
  "ai_summary_short": "<sintesi 3-5 frasi: chi è, carriera chiave, relazioni di potere, rischi giudiziari/reputazionali>",
  "residence_address": "<indirizzo di residenza completo se documentato, altrimenti stringa vuota>",
  "geographic_data": {{
    "city": "<città di residenza o attività principale>",
    "region": "<regione/provincia>",
    "country": "<paese>",
    "neighborhood": "<quartiere/zona se nota>"
  }},
  "osint_dashboard": {{
    "personal_profile": {{
      "birth_date": "<gg/mm/aaaa se nota>",
      "birth_place": "<luogo di nascita>",
      "origins": "<origini/background>",
      "education": "<formazione: titoli, università, anni>",
      "skills": ["<competenza documentata>"],
      "summary_lines": ["<bullet profilo con date e fatti chiave>"],
      "map_region": "<regione/paese>",
      "map_label": "<città o località principale>"
    }},
    "professional_highlights": ["<achievement verificato con data se possibile>"],
    "psychological_traits": [
      {{"trait": "<tratto>", "description": "<1 frase da fonti>", "level": "high|medium|low"}}
    ],
    "strengths_opportunities": ["<punto di forza documentato>"],
    "risks_threats": ["<rischio/vicenda giudiziaria con entità e anno>"],
    "career_timeline": [
      {{"period": "<periodo es. 1994-1999>", "title": "<ruolo/evento>", "description": "<dettaglio con nomi e contesto>", "icon": "document|briefcase|chart|people|megaphone|building|gavel"}}
    ],
    "power_network": [
      {{"label": "<persona o ente>", "rel": "<natura relazione>", "sector": "<settore>", "initials": "<2 lettere>"}}
    ]
  }}
}}

REGOLE:
- Estrai da Wikipedia e articoli: formazione, carriera cronologica, condanne, società, relazioni nominate
- Compila sempre geographic_data e birth_place quando le fonti li indicano (anche se parziali)
- residence_address solo se un indirizzo reale è documentato (non inventare civici)
- career_timeline: ordine cronologico, fino a 15 eventi con date precise quando disponibili
- power_network: fino a 12 nodi (persone, imprese, istituzioni, magistrati, politici)
- risks_threats: includi procedimenti penali, bancarotte, diffamazioni documentate
- Se una sezione ha dati nelle fonti fornite, NON lasciarla vuota
"""

_OSINT_REPORT_SYSTEM = """Sei un analista OSINT senior che redige DOSSIER di due diligence su persone fisiche.
Stile: investigativo, denso, professionale — come un rapporto HUMINT per intelligence analysis.
LINGUA: italiano esclusivo.

REGOLE FONDAMENTALI:
1. ESTRAZIONE MASSIVA: leggi TUTTE le fonti fornite (interne + web + Wikipedia + articoli completi).
   Se un fatto compare in una fonte, DEVI includerlo. Non scrivere "non emergono dati" se le fonti contengono informazioni.
2. PROFONDITÀ: minimo 3000 parole quando le fonti lo permettono. Ogni sezione deve essere sviluppata con paragrafi, non bullet vuoti.
3. CRONOLOGIA: ricostruisci la biografia in ordine temporale con date precise (gg/mm/aaaa o anno).
4. NOMI PROPRI: per ogni relazione citare nome completo, ruolo, ente, natura del legame, periodo, fonte [N].
5. VICENDE GIUDIZIARIE: per ogni procedimento — tribunale, anno, capi d'imputazione, esito, pena, co-imputati.
6. OPERAZIONI ECONOMICHE: società (ragione sociale, ruolo, periodo), partecipazioni, bancarotte, importi se documentati.
7. CITAZIONI: ogni fatto con [N] inline. Sezione ## Fonti obbligatoria con URL completi.
8. PRECISIONE: "non verificato" solo per ciò che NON compare in nessuna fonte fornita. Non speculare oltre le fonti.
9. NON focalizzarti su social media se esistono fonti giornalistiche/giudiziarie più rilevanti.
10. NON includere telefoni o dati interni sensibili nel corpo del report (solo in analisi operativa se strettamente necessario).

STRUTTURA OBBLIGATORIA DEL DOSSIER:

# DOSSIER OSINT — [NOME SOGGETTO]
<sottotitolo: qualifiche principali>
<1 riga: ambiti chiave del dossier>

## 1. Profilo biografico e percorso cronologico
### 1.1 Dati anagrafici e formazione
### 1.2 Carriera professionale — cronologia dettagliata
(paragrafi per periodo/decennio con date, ruoli, contesto politico/economico)
### 1.3 Attività letteraria, culturale e pubblicazioni
(elenco opere con editore e anno se disponibili)

## 2. Relazioni istituzionali, politiche e industriali
### 2.1 Relazioni con editoria/imprenditoria
### 2.2 Relazioni con il mondo politico
### 2.3 Relazioni nel mondo degli affari e della finanza
(per ogni persona: nome, ruolo, ente, natura rapporto, tematiche, data)

## 3. Operazioni economiche, partecipazioni e vicende giudiziarie
### 3.1 Partecipazioni societarie e strutture corporate
### 3.2 Procedimenti penali e civili (uno per sottosezione se multipli)
### 3.3 Riepilogo condanne e procedimenti (tabella markdown se possibile)

## 4. Altro — elementi supplementari
(stile di vita, media, controversie residue, pattern comportamentali documentati)

## Fonti
[1] Descrizione — URL"""

_OSINT_REPORT_USER = """Redigi il DOSSIER OSINT COMPLETO su {contact_name}.

Usa TUTTI i materiali sotto. La ricerca web include estratti Wikipedia e testi integrali di articoli:
estrai ogni fatto verificabile — biografia, formazione, carriera, relazioni nominate, società, processi, condanne, opere.

VIETATO:
- Scrivere "non emergono dati" per sezioni intere se le fonti contengono informazioni pertinenti
- Limitarsi a social media ignorando Wikipedia e stampa
- Report breve/superficiale quando le fonti sono ricche

DATI INTERNI:
{internal_context}

{fonti_block}

RICERCA WEB E FONTI ESTERNE:
{web_context}

Produci il dossier completo seguendo la struttura a 4 sezioni. Concludi con ## Fonti."""

_OSINT_CUSTOM_REPORT_APPENDIX = """
---
SOGGETTO: {contact_name}

MATERIALI DI RICERCA (obbligatori — usa tutti, cita ogni fatto con [N], concludi con ## Fonti e URL):

DATI INTERNI:
{internal_context}

{fonti_block}

RICERCA WEB E FONTI ESTERNE:
{web_context}
"""


def _build_report_prompt(
    contact_name: str,
    internal_context: str,
    fonti_block: str,
    web_context: str,
    custom_prompt: Optional[str] = None,
) -> str:
    internal = internal_context[:18000]
    fonti = fonti_block or "(nessuna fonte numerata)"
    web = web_context[:40000]
    if custom_prompt and custom_prompt.strip():
        return custom_prompt.strip() + _OSINT_CUSTOM_REPORT_APPENDIX.format(
            contact_name=contact_name,
            internal_context=internal,
            fonti_block=fonti,
            web_context=web,
        )
    return _OSINT_REPORT_USER.format(
        contact_name=contact_name,
        internal_context=internal,
        fonti_block=fonti,
        web_context=web,
    )


async def fetch_contact_meetings_data(db: AsyncSession, contact_id) -> List[Dict[str, Any]]:
    """Load meeting payloads for extraction (same shape as extract-profile endpoint)."""
    cid = contact_id if isinstance(contact_id, UUID) else UUID(str(contact_id))
    meetings_result = await db.execute(
        select(Meeting, MeetingParticipant)
        .join(MeetingParticipant)
        .where(MeetingParticipant.contact_id == cid)
        .order_by(Meeting.start_time.desc())
        .limit(_HISTORY_DB_LIMIT)
    )
    meeting_rows = meetings_result.all()
    seen_ids: set = set()
    unique_rows = []
    for row in meeting_rows:
        if row[0].id not in seen_ids:
            seen_ids.add(row[0].id)
            unique_rows.append(row)
    meeting_rows = unique_rows
    meeting_ids = [m.id for m, _ in meeting_rows]

    docs_by_meeting: dict = {}
    if meeting_ids:
        from app.models.meeting import MeetingDocument as MD
        docs_result = await db.execute(select(MD).where(MD.meeting_id.in_(meeting_ids)))
        for doc in docs_result.scalars().all():
            docs_by_meeting.setdefault(str(doc.meeting_id), []).append({
                "file_name": doc.file_name,
                "analysis_data": doc.analysis_data or {},
            })

    general_analysis_by_meeting: dict = {}
    if meeting_ids:
        gen_result = await db.execute(
            select(MeetingAnalysis).where(MeetingAnalysis.meeting_id.in_(meeting_ids))
        )
        for ana in gen_result.scalars().all():
            general_analysis_by_meeting[str(ana.meeting_id)] = ana.data or {}

    meetings_data = []
    for m, _mp in meeting_rows:
        mid = str(m.id)
        meetings_data.append({
            "id": mid,
            "title": m.title,
            "start_time": datetime_to_api_iso(m.start_time) if m.start_time else None,
            "end_time": datetime_to_api_iso(m.end_time) if m.end_time else None,
            "main_topic": m.main_topic,
            "description": m.description,
            "transcription": m.transcription,
            "transcription_summary": m.transcription_summary,
            "ai_summary": m.ai_summary,
            "transcription_diarized": m.transcription_diarized,
            "speaker_contact_map": m.speaker_contact_map,
            "documents": docs_by_meeting.get(mid, []),
            "contact_analysis": {},
            "general_analysis": general_analysis_by_meeting.get(mid, {}),
        })
    return meetings_data


def _assign_network_positions(nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for i, node in enumerate(nodes[:8]):
        x, y = _NETWORK_POSITIONS[i % len(_NETWORK_POSITIONS)]
        label = _clean_text(node.get("label"))
        initials = _clean_text(node.get("initials"))
        if not initials and label:
            initials = "".join(w[0] for w in label.split()[:2]).upper()[:2]
        out.append({
            "label": label,
            "rel": _clean_text(node.get("rel")),
            "sector": _clean_text(node.get("sector")),
            "initials": initials,
            "color": node.get("color") or _NETWORK_PALETTE[i % len(_NETWORK_PALETTE)],
            "x": x,
            "y": y,
        })
    return out


def _fill_empty(target: Dict[str, Any], key: str, value: Any) -> bool:
    """Set target[key] when value is non-empty and current value is empty. Returns True if set."""
    cleaned = _clean_text(value) if not isinstance(value, (int, float, bool)) else value
    if cleaned is None or cleaned == "":
        return False
    current = target.get(key)
    if isinstance(current, str) and current.strip():
        return False
    if current not in (None, "", [], {}):
        return False
    target[key] = cleaned if isinstance(cleaned, str) or cleaned is not None else value
    return True


def _merge_osint_dashboard(profile: Dict[str, Any], osint_payload: Dict[str, Any]) -> Dict[str, Any]:
    base = copy.deepcopy(profile)
    dashboard = osint_payload.get("osint_dashboard") or {}
    if not isinstance(dashboard, dict):
        dashboard = {}

    base["osint_dashboard"] = dashboard
    base["last_osint_enrichment"] = datetime.now(timezone.utc).isoformat()

    conf = _clean_text(osint_payload.get("confidence")) or "medium"
    if conf in ("high", "medium", "low"):
        base["osint_confidence"] = conf
        if conf in ("high", "medium") or base.get("extraction_confidence") in (None, "none", "low"):
            base["extraction_confidence"] = conf

    summary_short = _clean_text(osint_payload.get("ai_summary_short"))
    pp = dashboard.get("personal_profile") if isinstance(dashboard.get("personal_profile"), dict) else {}
    if pp:
        lines = pp.get("summary_lines") or []
        if isinstance(lines, list) and lines:
            base["ai_summary"] = " ".join(_clean_text(x) for x in lines[:5] if _clean_text(x))
        elif summary_short:
            base["ai_summary"] = summary_short
    elif summary_short:
        base["ai_summary"] = summary_short

    strengths = dashboard.get("strengths_opportunities") or []
    if strengths:
        existing = list(base.get("strengths_skills") or [])
        base["strengths_skills"] = list(dict.fromkeys(existing + [s for s in strengths if _clean_text(s)]))

    risks = dashboard.get("risks_threats") or []
    if risks:
        existing = list(base.get("risks_weaknesses") or [])
        base["risks_weaknesses"] = list(dict.fromkeys(existing + [r for r in risks if _clean_text(r)]))

    power = dashboard.get("power_network") or []
    if power:
        positioned = _assign_network_positions(power)
        dashboard["power_network"] = positioned
        base["osint_dashboard"] = dashboard
        base["relationship_map"] = positioned

    # Promote AI geo / anagrafica into form-backed profile_data keys
    geo = dict(base.get("geographic_data") or {}) if isinstance(base.get("geographic_data"), dict) else {}
    payload_geo = osint_payload.get("geographic_data")
    if isinstance(payload_geo, dict):
        for k in ("city", "region", "country", "neighborhood"):
            _fill_empty(geo, k, payload_geo.get(k))
    if pp:
        _fill_empty(geo, "city", pp.get("map_label"))
        _fill_empty(geo, "region", pp.get("map_region"))
        # map_region sometimes is "Italia" / country — keep as region if city already set
        if not geo.get("country") and _clean_text(pp.get("map_region")) in (
            "Italia", "Italy", "IT", "France", "Francia", "Germany", "Germania", "Spain", "Spagna",
        ):
            _fill_empty(geo, "country", pp.get("map_region"))
    if any(geo.get(k) for k in ("city", "region", "country", "neighborhood")):
        base["geographic_data"] = geo

    dati = dict(base.get("dati_personali") or {}) if isinstance(base.get("dati_personali"), dict) else {}
    if pp:
        _fill_empty(dati, "birth_place", pp.get("birth_place"))
    if dati:
        base["dati_personali"] = dati

    residence = (
        _clean_text(osint_payload.get("residence_address"))
        or _clean_text(osint_payload.get("address"))
    )
    if residence:
        base["residence_address"] = residence

    # Compact contact-column hints for the API layer (fill-empty only)
    contact_updates: Dict[str, str] = {}
    if residence:
        contact_updates["address"] = residence
    elif geo.get("city") or geo.get("region"):
        # Soft address line from city/region when no street address
        soft = ", ".join(x for x in [geo.get("city"), geo.get("region"), geo.get("country")] if _clean_text(x))
        if soft:
            contact_updates["address"] = soft
    if geo.get("region"):
        contact_updates["province"] = str(geo["region"])
    birth = _clean_text(dati.get("birth_place") or (pp.get("birth_place") if pp else None))
    if birth:
        contact_updates["birth_place"] = birth
    if contact_updates:
        base["_osint_contact_updates"] = contact_updates

    keys = set(base.get("ai_sourced_keys") or [])
    keys.update([
        "osint_dashboard", "ai_summary", "strengths_skills",
        "risks_weaknesses", "relationship_map",
        "geographic_data", "dati_personali", "residence_address",
    ])
    base["ai_sourced_keys"] = list(keys)
    return base


def _osint_models() -> List[str]:
    from app.routers.contact_chat import _osint_report_models
    return _osint_report_models()


def _osint_http_timeout() -> int:
    return max(
        120,
        int(getattr(settings, "OSINT_ENRICHMENT_TIMEOUT_SEC", 300) or 300),
        int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140) or 140),
    )


async def _openrouter_json(prompt: str, system: str, max_tokens: int = 6000) -> Optional[Dict[str, Any]]:
    api_key = _clean_text(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return None
    base = (_clean_text(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    timeout = _osint_http_timeout()
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean_text(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean_text(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Contact Enrichment"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    for model in _osint_models():
        try:
            _t0 = time.monotonic()
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.08,
                        "max_tokens": max_tokens,
                        **openrouter_usage_payload(),
                    },
                )
                if r.status_code >= 400:
                    logger.warning("OSINT dashboard JSON failed model=%s status=%s", model, r.status_code)
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=r.json().get("usage"),
                    module="osint_enrichment",
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        _clean_text(p.get("text"))
                        for p in content
                        if isinstance(p, dict) and _clean_text(p.get("text"))
                    )
                parsed = _safe_json(_clean_text(content))
                if parsed:
                    logger.info("OSINT dashboard JSON ok model=%s", model)
                    return parsed
        except Exception as e:
            logger.warning("OSINT dashboard JSON error model=%s: %s", model, e)
    return None


async def _openrouter_markdown(prompt: str, system: str, max_tokens: int = 8000) -> str:
    api_key = _clean_text(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return ""
    base = (_clean_text(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    timeout = _osint_http_timeout()
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    for model in _osint_models():
        try:
            _t0 = time.monotonic()
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.1,
                        "max_tokens": max_tokens,
                        **openrouter_usage_payload(),
                    },
                )
                if r.status_code >= 400:
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=r.json().get("usage"),
                    module="osint_enrichment",
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        _clean_text(p.get("text"))
                        for p in content
                        if isinstance(p, dict) and _clean_text(p.get("text"))
                    )
                text = _clean_text(content)
                if text:
                    logger.info("OSINT report markdown ok model=%s len=%d", model, len(text))
                    return text
        except Exception as e:
            logger.warning("OSINT report markdown error model=%s: %s", model, e)
    return ""


def _build_web_source_block(web_sources: List[dict], internal_count: int) -> Tuple[str, str]:
    web_src_lines = []
    for i, ws in enumerate(web_sources, start=internal_count + 1):
        url = ws.get("url", "")
        label = ws.get("label", "Risultato web")
        web_src_lines.append(f"[{i}] {label} — {url}")
    fonti_block = ""
    if web_src_lines:
        fonti_block = "FONTI WEB:\n" + "\n".join(web_src_lines)
    return fonti_block, "\n".join(web_src_lines)


def _extra_hints_from_profile(pd: Dict[str, Any]) -> List[str]:
    hints: List[str] = []
    if pd.get("work_experiences"):
        we = pd["work_experiences"][0]
        if isinstance(we, dict) and we.get("company"):
            hints.append(str(we["company"]))
    geo = pd.get("geographic_data") or {}
    if isinstance(geo, dict) and geo.get("city"):
        hints.append(str(geo["city"]))
    return hints


async def enrich_contact_osint(
    db: AsyncSession,
    contact_id: str,
    contact_name: str,
    existing_profile: Optional[Dict[str, Any]] = None,
    custom_prompt: Optional[str] = None,
    skip_dashboard: bool = False,
) -> Dict[str, Any]:
    """
    Full enrichment pipeline. Returns:
      { profile_data, report_markdown, warning?, web_sources_count, meetings_count, report_title? }

    When custom_prompt is set, generates the report from user instructions (skip_dashboard defaults True).
    """
    from app.routers.contact_chat import _build_contact_context, _fetch_web_context
    from app.services.spiderfoot_service import merge_spiderfoot_into_profile

    existing = existing_profile or {}
    warnings: List[str] = []
    use_custom = bool(custom_prompt and custom_prompt.strip())
    skip_dash = skip_dashboard or use_custom

    try:
        meetings_data = await fetch_contact_meetings_data(db, contact_id)

        # Parallel: profile extraction + internal context + web research
        research_profile = copy.deepcopy(existing) if existing else {}
        research_profile.setdefault("email", research_profile.get("email") or "")
        research_profile.setdefault("phone", research_profile.get("phone") or "")

        profile, (context, _name, sources_block), (web_text, web_sources, web_extras) = await asyncio.gather(
            extract_contact_profile(
                contact_id=contact_id,
                contact_name=contact_name,
                meetings=meetings_data,
                existing_profile=existing,
            ),
            _build_contact_context(db, contact_id),
            _fetch_web_context(
                contact_name,
                extra_hints=_extra_hints_from_profile(existing),
                contact_profile=research_profile,
            ),
        )

        if not isinstance(profile, dict):
            profile = copy.deepcopy(existing) if existing else {}

        internal_count = len(re.findall(r"^\[\d+\]", sources_block or "", re.MULTILINE))
        fonti_block, _ = _build_web_source_block(web_sources, internal_count)

        ctx_parts = [context or "(nessun dato interno)"]
        if sources_block:
            ctx_parts.append(sources_block)
        internal_context = "\n\n".join(ctx_parts)
        web_context = web_text or "(nessun risultato web — usa solo dati interni)"
        combined_fonti = (sources_block or "") + ("\n\n" + fonti_block if fonti_block else "")

        report_prompt = _build_report_prompt(
            contact_name=contact_name,
            internal_context=internal_context,
            fonti_block=combined_fonti,
            web_context=web_context,
            custom_prompt=custom_prompt if use_custom else None,
        )

        if skip_dash:
            report_md = await _openrouter_markdown(
                report_prompt,
                _OSINT_REPORT_SYSTEM,
                max_tokens=8000,
            )
            osint_payload = None
        else:
            structure_prompt = _OSINT_STRUCTURE_PROMPT.format(
                contact_name=contact_name,
                internal_context=internal_context[:20000],
                fonti_block=fonti_block or "(nessuna fonte web numerata)",
                web_context=web_context[:35000],
            )
            osint_payload, report_md = await asyncio.gather(
                _openrouter_json(structure_prompt, _OSINT_DASHBOARD_SYSTEM, max_tokens=5000),
                _openrouter_markdown(report_prompt, _OSINT_REPORT_SYSTEM, max_tokens=8000),
            )

        if osint_payload:
            profile = _merge_osint_dashboard(profile, osint_payload)
        elif not skip_dash:
            warnings.append("Dashboard strutturata non generata — verifica OPENROUTER_API_KEY o modelli")

        if report_md:
            profile["last_osint_report"] = report_md
        else:
            warnings.append("Rapporto OSINT non generato — verifica OPENROUTER_API_KEY o timeout")

        spiderfoot_data = (web_extras or {}).get("spiderfoot") or {}
        if spiderfoot_data.get("enabled"):
            profile = merge_spiderfoot_into_profile(profile, spiderfoot_data)

        if not web_sources:
            warnings.append("Nessun risultato web trovato")
        if profile.get("osint_confidence") == "low":
            warnings.append("Affidabilità bassa: pochi dati verificabili")
        if not meetings_data and not web_sources:
            warnings.append("Nessuna riunione né risultato web disponibile")

        return {
            "profile_data": profile,
            "report_markdown": report_md or "",
            "warning": " — ".join(warnings) if warnings else None,
            "web_sources_count": len(web_sources),
            "meetings_count": len(meetings_data),
            "spiderfoot_event_count": int(spiderfoot_data.get("event_count") or 0),
            "spiderfoot_scan_count": len(spiderfoot_data.get("scans") or []),
        }
    except Exception as e:
        logger.error("enrich_contact_osint failed contact_id=%s: %s", contact_id, e, exc_info=True)
        fallback = copy.deepcopy(existing) if existing else {}
        return {
            "profile_data": fallback,
            "report_markdown": "",
            "warning": f"Errore enrichment: {type(e).__name__}",
            "web_sources_count": 0,
            "meetings_count": 0,
            "error": str(e),
        }
