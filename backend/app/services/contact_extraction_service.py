"""
Contact profile extraction service.
Extracts structured profile data from meeting transcripts, notes, summaries, documents.
Only populates fields when information is clearly stated — never guesses.

Two-pass approach:
  Pass 1 — factual extraction (demographics, contact info, work, education, skills)
  Pass 2 — behavioral analysis (opinions, sentiment, leadership, personality) from direct quotes only
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings
from app.services.ai_usage import current_usage_module, openrouter_usage_payload, record_openrouter_usage

logger = logging.getLogger(__name__)

# ── History window constants ──────────────────────────────────────────────────
# Router fetches at most _HISTORY_DB_LIMIT meetings (most recent first).
# If content still hits the char ceiling, service rebuilds with _HISTORY_FALLBACK.
# Rationale: a 3-hour meeting ≈ 117k chars raw; even 1 meeting fills the 24k factual cap.
# More meetings = more RAM + processing, but same content in the prompt after truncation.
_HISTORY_DB_LIMIT = 15      # DB-level cap (enforced in router, documented here)
_HISTORY_FALLBACK = 3       # Rebuild with this many if ceiling is hit
_FACTUAL_CEILING = 23_500   # Chars — if factual_text reaches here, trigger fallback


def _clean_text(s: Any) -> str:
    return str(s or "").strip()


def _safe_json(text: str) -> Optional[Dict[str, Any]]:
    text = _clean_text(text)
    if not text:
        return None
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, flags=re.S)
    if m:
        try:
            parsed = json.loads(m.group(0))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            pass
    return None


# ── Complete schema for all profile sections ────────────────────────────────

EMPTY_PROFILE_DATA: Dict[str, Any] = {
    # ── Profilo demografico (from CRM form) ──────────────────────────────────
    "profilo_demografico": {
        "children_count": None,       # int or null
        "marital_status": "",         # e.g. "Celibe", "Sposato"
        "notes": "",
    },
    # ── Dati personali (from CRM form) ──────────────────────────────────────
    "dati_personali": {
        "birth_place": "",
        "tax_code": "",
        "passport_number": "",
        "passport_authority": "",
        "passport_expiry": "",
    },
    # ── Emergency contacts list ──────────────────────────────────────────────
    "emergency_contacts": [],
    # [{"name": "", "relationship": "", "phone": "", "address": ""}]

    # ── Previous addresses list ──────────────────────────────────────────────
    "previous_addresses": [],
    # [{"city": "", "country": "", "from_date": "", "to_date": ""}]

    # ── Work experiences list ────────────────────────────────────────────────
    "work_experiences": [],
    # [{"company": "", "position": "", "responsibilities": "", "start_date": "", "end_date": ""}]

    # ── Education list ───────────────────────────────────────────────────────
    "education": [],
    # [{"course": "", "institution": "", "start_date": "", "end_date": "", "grade": ""}]

    # ── Languages list ───────────────────────────────────────────────────────
    "languages": [],
    # [{"language": "", "level": ""}]  level: Madrelingua/Avanzato/Intermedio/Base

    # ── Skills (flat list) ───────────────────────────────────────────────────
    "skills": [],

    # ── Job preferences ──────────────────────────────────────────────────────
    "job_preferences": {
        "desired_role": "",
        "desired_salary": "",
        "availability_bonus": "",
        "location_preferences": "",
    },
    # ── Availability ─────────────────────────────────────────────────────────
    "availability": {
        "employment_type": "",   # full-time/part-time/freelance/etc.
        "start_date": "",
    },
    # ── Certifications list ──────────────────────────────────────────────────
    "certifications": [],
    # [{"name": "", "issuer": "", "issue_date": "", "expiry_date": ""}]

    # ── Projects list ────────────────────────────────────────────────────────
    "projects": [],
    # [{"name": "", "description": "", "role": "", "start_date": "", "end_date": ""}]

    # ── References list ──────────────────────────────────────────────────────
    "references": [],
    # [{"name": "", "relationship": "", "contact": ""}]

    # ── Hobby e interessi (free text + structured list) ──────────────────────
    "hobbies_interests_text": "",
    "hobbies": [],

    # ── Social media & portfolio ─────────────────────────────────────────────
    "social_media": {
        "linkedin": "",
        "github": "",
        "portfolio": "",
        "twitter": "",
        "facebook": "",
        "instagram": "",
        "other": [],
    },
    # ── Legal declarations (manual-only, never set by AI) ───────────────────
    "legal_declarations": {
        "data_processing_consent": False,
        "information_accuracy": False,
        "email_communication": False,
        "phone_communication": False,
        "sms_communication": False,
    },
    # ── Communication preferences ────────────────────────────────────────────
    "communication_preferences": {
        "email": False,
        "phone": False,
        "sms": False,
        "whatsapp": False,
        "telegram": False,
    },
    # ── Additional notes ─────────────────────────────────────────────────────
    "additional_notes": "",

    # ── Care details ─────────────────────────────────────────────────────────
    "care_details": {
        "folder": "",
        "title": "",
        "notes": "",
    },

    # ── Geographic data (behavioral section) ─────────────────────────────────
    "geographic_data": {
        "city": "",
        "region": "",
        "country": "",
        "neighborhood": "",
    },
    # ── Digital identity (behavioral section) ────────────────────────────────
    "digital_identity": {
        "linkedin": "",
        "twitter": "",
        "facebook": "",
        "instagram": "",
        "website": "",
        "other_social": [],
        "email_addresses": [],
    },
    # ── Skills split by type ─────────────────────────────────────────────────
    "skills_technical": [],
    "skills_transversal": [],

    # ── Interests & passions ─────────────────────────────────────────────────
    "interests_passions": [],

    # ── Relationships & social networks ──────────────────────────────────────
    "relationships": {
        "family": [],
        "friends": [],
        "professional": [],
        "social_networks": [],
    },
    # ── Personal & Behavioral Identity ──────────────────────────────────────
    "personal_behavioral_identity": {
        "personality_traits": [],
        "values": [],
        "communication_style": "",
        "decision_making": "",
        "conflict_style": "",
    },
    # ── Emotions & Well-Being ────────────────────────────────────────────────
    "emotions_wellbeing": {
        "emotional_state": "",
        "stress_triggers": [],
        "coping_mechanisms": [],
        "wellbeing_notes": "",
    },
    # ── Motivations & Goals ──────────────────────────────────────────────────
    "motivations_goals": {
        "short_term": [],
        "long_term": [],
        "drivers": [],
        "aspirations": [],
    },
    # ── Habits ───────────────────────────────────────────────────────────────
    "habits": {
        "daily_routine": "",
        "work_habits": [],
        "lifestyle": [],
        "other": [],
    },
    # ── Limitations, challenges, difficulties ────────────────────────────────
    "limitations_challenges": {
        "personal": [],
        "professional": [],
        "behavioral": [],
    },
    # ── Negative habits / vices ──────────────────────────────────────────────
    "negative_habits": [],

    # ── Personal finances ────────────────────────────────────────────────────
    "personal_finances": {
        "income_range": "",
        "financial_goals": [],
        "financial_stress": "",
        "investment_interests": [],
    },
    # ── Life plans ───────────────────────────────────────────────────────────
    "life_plans": {
        "short_term": [],
        "medium_term": [],
        "long_term": [],
    },
    # ── Religion & spirituality ──────────────────────────────────────────────
    "religion_spirituality": {
        "religion": "",
        "practice_level": "",
        "beliefs": [],
        "notes": "",
    },
    # ── AI-generated insight scores ──────────────────────────────────────────
    "influence_level": 0,
    "communication_style_score": 0,
    "motivations_score": 0,
    "opinions_positions": [],
    "insights_notes": [],
    "strengths_skills": [],
    "risks_weaknesses": [],
    "ai_summary": "",
    "last_ai_extraction": None,
    # Tracks which top-level keys were populated by AI (not manually)
    "ai_sourced_keys": [],
    # Data quality indicator — set after extraction
    "extraction_confidence": "none",  # none | low | medium | high
    "direct_quote_count": 0,
}


# ── Prompts ──────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """Analista OSINT/HUMINT esperto.
Solo JSON valido. No markdown. No testo esterno.

REGOLA ASSOLUTA:
- Solo ciò che è esplicitamente nel testo. Non dedurre. Non inventare.
- Info assente → "" o null o [].
- Meno di 3 citazioni dirette → campi comportamentali vuoti.
- Testo descrittivo in italiano."""

# ── Pass 1: Factual extraction ────────────────────────────────────────────────

_FACTUAL_PROMPT = """Analizza il seguente contenuto riguardante {contact_name} ed estrai SOLO fatti esplicitamente dichiarati.

CONTENUTO:
{content}

ISTRUZIONE CRITICA:
- Estrai SOLO dati di fatto (nome, luogo, data, azienda, ruolo, link, telefono, ecc.)
- Se un campo non è menzionato esplicitamente → stringa vuota "" o lista vuota []
- NON analizzare lo stile comunicativo, le opinioni o il comportamento in questo passaggio
- legal_declarations: lascia sempre tutti i valori a false (mai modificabili da AI)

Restituisci SOLO questo JSON:
{{
  "profilo_demografico": {{
    "children_count": <numero intero SOLO se chiaramente dichiarato, altrimenti null>,
    "marital_status": "<Celibe/Nubile/Sposato/Separato/Divorziato/Vedovo SOLO se dichiarato esplicitamente, altrimenti ''>",
    "notes": "<note demografiche letteralmente presenti nel testo>"
  }},
  "dati_personali": {{
    "birth_place": "<SOLO se dichiarato>",
    "tax_code": "<SOLO se dichiarato>",
    "passport_number": "<SOLO se dichiarato>",
    "passport_authority": "<SOLO se dichiarato>",
    "passport_expiry": "<SOLO se dichiarato>"
  }},
  "emergency_contacts": [
    {{"name": "<nome>", "relationship": "<relazione>", "phone": "<telefono>", "address": "<indirizzo>"}}
  ],
  "previous_addresses": [
    {{"city": "<città>", "country": "<paese>", "from_date": "<da>", "to_date": "<a>"}}
  ],
  "work_experiences": [
    {{"company": "<azienda>", "position": "<posizione>", "responsibilities": "<responsabilità>", "start_date": "<da>", "end_date": "<a>"}}
  ],
  "education": [
    {{"course": "<titolo/corso>", "institution": "<istituzione>", "start_date": "<da>", "end_date": "<a>", "grade": "<voto>"}}
  ],
  "languages": [
    {{"language": "<lingua>", "level": "<Madrelingua|Avanzato|Intermedio|Base>"}}
  ],
  "skills": ["<competenza menzionata letteralmente>"],
  "skills_technical": ["<competenza tecnica menzionata letteralmente>"],
  "skills_transversal": ["<competenza trasversale menzionata letteralmente>"],
  "job_preferences": {{
    "desired_role": "<SOLO se dichiarato>",
    "desired_salary": "<SOLO se dichiarato>",
    "availability_bonus": "<SOLO se dichiarato>",
    "location_preferences": "<SOLO se dichiarato>"
  }},
  "availability": {{
    "employment_type": "<Full-time/Part-time/Freelance/Consulenza SOLO se dichiarato>",
    "start_date": "<SOLO se dichiarato>"
  }},
  "certifications": [
    {{"name": "<nome>", "issuer": "<ente>", "issue_date": "<data>", "expiry_date": "<scadenza>"}}
  ],
  "projects": [
    {{"name": "<nome>", "description": "<descrizione>", "role": "<ruolo>", "start_date": "<da>", "end_date": "<a>"}}
  ],
  "references": [
    {{"name": "<nome>", "relationship": "<relazione>", "contact": "<contatto>"}}
  ],
  "hobbies_interests_text": "<SOLO se dichiarato>",
  "hobbies": ["<hobby dichiarato esplicitamente>"],
  "interests_passions": ["<interesse dichiarato esplicitamente>"],
  "social_media": {{
    "linkedin": "<URL/username SOLO se dichiarato>",
    "github": "<SOLO se dichiarato>",
    "portfolio": "<SOLO se dichiarato>",
    "twitter": "<SOLO se dichiarato>",
    "facebook": "<SOLO se dichiarato>",
    "instagram": "<SOLO se dichiarato>",
    "other": []
  }},
  "digital_identity": {{
    "linkedin": "<SOLO se dichiarato>",
    "twitter": "<SOLO se dichiarato>",
    "facebook": "<SOLO se dichiarato>",
    "instagram": "<SOLO se dichiarato>",
    "website": "<SOLO se dichiarato>",
    "other_social": [],
    "email_addresses": ["<email alternativa SOLO se dichiarata>"]
  }},
  "geographic_data": {{
    "city": "<SOLO se dichiarata>",
    "region": "<SOLO se dichiarata>",
    "country": "<SOLO se dichiarato>",
    "neighborhood": "<SOLO se dichiarato>"
  }},
  "communication_preferences": {{
    "email": <true SOLO se la persona ha esplicitamente preferito email>,
    "phone": <true SOLO se ha preferito telefono>,
    "sms": <true SOLO se ha preferito SMS>,
    "whatsapp": <true SOLO se ha preferito WhatsApp>,
    "telegram": <true SOLO se ha preferito Telegram>
  }},
  "relationships": {{
    "family": ["<familiare menzionato con nome o ruolo>"],
    "friends": ["<amico o cerchia menzionati>"],
    "professional": ["<collega/partner professionale menzionato>"],
    "social_networks": []
  }},
  "personal_finances": {{
    "income_range": "<SOLO se dichiarato esplicitamente>",
    "financial_goals": ["<obiettivo finanziario dichiarato>"],
    "financial_stress": "<SOLO se dichiarato esplicitamente>",
    "investment_interests": ["<investimento dichiarato>"]
  }},
  "life_plans": {{
    "short_term": ["<piano dichiarato esplicitamente>"],
    "medium_term": ["<piano dichiarato esplicitamente>"],
    "long_term": ["<piano dichiarato esplicitamente>"]
  }},
  "religion_spirituality": {{
    "religion": "<SOLO se dichiarato>",
    "practice_level": "<SOLO se dichiarato>",
    "beliefs": ["<credenza dichiarata>"],
    "notes": ""
  }},
  "additional_notes": "<osservazioni fattuali importanti non classificabili altrove>",
  "ai_sourced_keys": ["<chiavi top-level popolate in questo JSON>"]
}}"""

# ── Pass 2: Behavioral analysis ────────────────────────────────────────────────

_BEHAVIORAL_PROMPT = """Analizza il comportamento di {contact_name} basandoti ESCLUSIVAMENTE sulle sue citazioni dirette e sull'analisi fornita.

CITAZIONI DIRETTE DI {contact_name} ({quote_count} citazioni):
{direct_quotes}

ANALISI PRE-ELABORATA DA RIUNIONI:
{meeting_analysis}

REGOLE FONDAMENTALI:
1. Analizza ciò che è dimostrabile dalle citazioni dirette OPPURE dall'analisi pre-elaborata fornita sopra.
2. Gestione dei punteggi in base alla disponibilità dei dati:
   - Se hai ≥3 citazioni dirette: calcola i punteggi normalmente da 0 a 100.
   - Se hai <3 citazioni ma HAI dati di ANALISI PRE-ELABORATA: stima i punteggi dall'analisi (massimo 70; indica nella sintesi "Basato su analisi pre-elaborata, non su citazioni dirette").
   - Se hai 0 citazioni E 0 analisi pre-elaborate: imposta tutti i punteggi a 0 e lascia vuote tutte le liste.
3. NON fare deduzioni non supportate da evidenze. NON basarti su stereotipi.
4. Per ogni elemento in opinions_positions, insights_notes, strengths_skills, risks_weaknesses → indica la fonte (citazione o analisi pre-elaborata).
5. I punteggi 0-100 rappresentano:
   - influence_level: % di tempo di parola, quante volte gli altri rispondono, se prende iniziativa
   - communication_style_score: 0=molto passivo/vago, 50=bilanciato, 100=molto assertivo/strutturato
   - motivations_score: 0=demotivato/scoraggiato, 50=neutro, 100=molto motivato/entusiasta
6. Se il punteggio non è calcolabile da nessuna evidenza → usa 0 (non 50).

Restituisci SOLO questo JSON:
{{
  "personal_behavioral_identity": {{
    "personality_traits": ["<tratto OSSERVATO nelle citazioni, con esempio>"],
    "values": ["<valore ESPLICITAMENTE dichiarato, citare la frase>"],
    "communication_style": "<stile OSSERVATO: es. 'Diretto e strutturato — usa frasi brevi e dati concreti'>",
    "decision_making": "<stile decisionale OSSERVATO nelle citazioni>",
    "conflict_style": "<gestione conflitti OSSERVATA, o '' se non rilevabile>"
  }},
  "emotions_wellbeing": {{
    "emotional_state": "<stato emotivo OSSERVATO nelle citazioni o '' se non rilevabile>",
    "stress_triggers": ["<causa stress DICHIARATA esplicitamente>"],
    "coping_mechanisms": ["<meccanismo OSSERVATO, non dedotto>"],
    "wellbeing_notes": "<note basate solo su evidenza diretta>"
  }},
  "motivations_goals": {{
    "short_term": ["<obiettivo DICHIARATO esplicitamente a breve termine>"],
    "long_term": ["<obiettivo DICHIARATO esplicitamente a lungo termine>"],
    "drivers": ["<motivazione DICHIARATA: cita la frase>"],
    "aspirations": ["<aspirazione DICHIARATA: cita la frase>"]
  }},
  "habits": {{
    "daily_routine": "<routine DESCRITTA esplicitamente o ''>",
    "work_habits": ["<abitudine lavorativa OSSERVATA/DICHIARATA>"],
    "lifestyle": ["<stile di vita MENZIONATO esplicitamente>"],
    "other": []
  }},
  "limitations_challenges": {{
    "personal": ["<limitazione personale DICHIARATA esplicitamente>"],
    "professional": ["<sfida professionale DICHIARATA esplicitamente>"],
    "behavioral": ["<difficoltà comportamentale OSSERVATA nelle citazioni>"]
  }},
  "negative_habits": ["<abitudine negativa DICHIARATA esplicitamente>"],
  "influence_level": <0-100, SOLO da evidenza oggettiva: 0 se <3 citazioni dirette>,
  "communication_style_score": <0-100, SOLO da citazioni dirette: 0 se <3 citazioni dirette>,
  "motivations_score": <0-100, SOLO da citazioni dirette: 0 se <3 citazioni dirette>,
  "opinions_positions": [
    "<OPINIONE o POSIZIONE DICHIARATA con citazione testuale: 'Secondo {contact_name}: \"...\"'>"],
  "insights_notes": [
    "<insight OSSERVABILE con evidenza specifica dalle citazioni>"],
  "strengths_skills": [
    "<punto di forza DIMOSTRATO con esempio dalla conversazione>"],
  "risks_weaknesses": [
    "<rischio o debolezza EMERGENTE DA CITAZIONI SPECIFICHE>"],
  "ai_summary": "<sintesi del profilo in 3-5 frasi, SOLO su informazioni verificate — se <3 citazioni scrivi 'Dati insufficienti per un profilo comportamentale affidabile'>",
  "ai_sourced_keys": ["<chiavi top-level popolate in questo JSON>"]
}}"""

_QUESTIONNAIRE_PREFILL_PROMPT = """Analizza il profilo di {contact_name} e assegna risposte Likert (1-5) alle domande del questionario.

CONTESTO PROFILO:
{context}

QUESTIONARIO: {questionnaire_name}
DOMANDE:
{questions_text}

Scala: 1=Fortemente in disaccordo, 2=In disaccordo, 3=Neutro, 4=D'accordo, 5=Fortemente d'accordo.

REGOLE:
- Usa 3 (neutro) se non hai evidenza sufficiente per una domanda specifica.
- Non assegnare valori estremi (1 o 5) senza una citazione diretta che lo giustifichi.
- Ogni risposta deve essere basata su un comportamento o dichiarazione osservata, non su supposizioni.
- Se il profilo non contiene dati comportamentali affidabili, assegna 3 a tutte le domande e imposta confidence=0.1.

Rispondi SOLO con JSON:
{{
  "responses": {{
    "<id_domanda>": <1-5>,
    ...
  }},
  "confidence": <0.0-1.0>,
  "notes": "<spiegazione breve delle basi delle risposte>"
}}"""


# ── OpenRouter helpers ────────────────────────────────────────────────────────

def _openrouter_models() -> List[str]:
    raw = _clean_text(getattr(settings, "OPENROUTER_MODEL_CANDIDATES", ""))
    if raw:
        out = [x.strip() for x in raw.split(",") if x.strip()]
        if out:
            return out
    return [
        "mistralai/mistral-7b-instruct:free",
        "meta-llama/llama-3.1-8b-instruct:free",
        "qwen/qwen-2.5-7b-instruct:free",
        "google/gemma-2-9b-it:free",
    ]


async def _openrouter_json(prompt: str, system: str = _SYSTEM_PROMPT) -> Optional[Dict[str, Any]]:
    if not bool(getattr(settings, "MEETING_ANALYSIS_ENABLE_AI", True)):
        logger.info("Contact extraction: AI disabled via MEETING_ANALYSIS_ENABLE_AI")
        return None
    api_key = _clean_text(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        logger.warning("Contact extraction: OPENROUTER_API_KEY not configured — AI calls skipped")
        return None
    base = (
        _clean_text(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1"
    ).rstrip("/")
    timeout = max(30, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140)))
    models = _openrouter_models()
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean_text(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean_text(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Contact Extraction"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    last_error: Optional[str] = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            try:
                # response_format is intentionally omitted: many free models on OpenRouter
                # reject json_object mode with a 400, which causes the entire fallback chain
                # to fail silently. The system prompt + _safe_json extraction handles JSON.
                payload = {
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.05,
                    **openrouter_usage_payload(),
                }
                _t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if r.status_code >= 400:
                    try:
                        err_body = r.json()
                    except Exception:
                        err_body = r.text
                    last_error = f"{model} status={r.status_code} body={str(err_body)[:200]}"
                    logger.warning("OpenRouter failed for contact extraction: %s", last_error)
                    continue
                body = r.json()
                choices = body.get("choices") or []
                if not choices:
                    last_error = f"{model}: no choices in response"
                    logger.warning("Contact extraction no choices: %s", last_error)
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage"),
                    module=current_usage_module() or "contact_extraction",  # context: contact_extraction | questionnaire_fill
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                content = choices[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        _clean_text(p.get("text"))
                        for p in content
                        if isinstance(p, dict) and _clean_text(p.get("text"))
                    )
                parsed = _safe_json(_clean_text(content))
                if parsed is not None:
                    logger.info("Contact extraction succeeded with model=%s", model)
                    return parsed
                last_error = f"{model}: non-JSON response: {_clean_text(content)[:200]}"
                logger.warning("Contact extraction non-JSON: %s", last_error)
            except Exception as e:
                last_error = f"{model}: {e}"
                logger.warning("Contact extraction exception: %s", last_error)
                continue

    logger.error("Contact extraction: all models failed. Last error: %s", last_error)
    return None


# ── Speaker attribution helpers ────────────────────────────────────────────────

def _get_speaker_for_utterance(
    u: Dict[str, Any],
    utterance_idx: int,
    speaker_map: Dict[str, Any],
) -> Optional[str]:
    """
    Returns the contact_id assigned to a specific utterance.
    Checks per-utterance override key first, then global speaker_label mapping.
    Per-utterance key format: __u__{start_ms}_{end_ms}_{utterance_index}
    """
    start_ms = u.get("start_ms", 0)
    end_ms = u.get("end_ms", 0)
    override_key = f"__u__{start_ms}_{end_ms}_{utterance_idx}"
    # Per-utterance override takes precedence
    if override_key in speaker_map:
        return _clean_text(speaker_map[override_key]) or None
    # Fall back to global speaker_label mapping
    spk = _clean_text(u.get("speaker_label") or "")
    if spk and spk in speaker_map:
        return _clean_text(speaker_map[spk]) or None
    return None


# ── Content builder ───────────────────────────────────────────────────────────

class MeetingContent:
    """Structured content extracted from meetings for a specific contact."""

    def __init__(self) -> None:
        self.direct_quotes: List[str] = []       # "Speaker 1 [0:15]: text..."
        self.other_content: List[str] = []       # summaries, docs, general context
        self.analysis_snippets: List[str] = []   # from MeetingAnalysis per-person data
        self.meeting_count: int = 0

    @property
    def quote_count(self) -> int:
        return len(self.direct_quotes)

    def factual_text(self, max_chars: int = 24000) -> str:
        parts = self.other_content + self.direct_quotes
        return _truncate_joined(parts, max_chars)

    def behavioral_text(self, max_chars: int = 12000) -> str:
        return _truncate_joined(self.direct_quotes, max_chars)

    def analysis_text(self, max_chars: int = 4000) -> str:
        return _truncate_joined(self.analysis_snippets, max_chars)


def _truncate_joined(parts: List[str], max_chars: int) -> str:
    joined = "\n".join(parts)
    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n...[troncato]"
    return joined


def _ms_to_hms(ms: int) -> str:
    s = ms // 1000
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def _extract_per_person_analysis(
    contact_id: str,
    contact_name: str,
    contact_analysis: Dict[str, Any],
    general_analysis: Dict[str, Any],
) -> List[str]:
    """Extract per-person behavioral data from pre-computed MeetingAnalysis."""
    snippets: List[str] = []

    # contact_analysis is analysis specific to this contact (analysis_type scoped)
    for source in (contact_analysis, general_analysis):
        if not isinstance(source, dict):
            continue

        # Look for per_person array (from _MeetingAnalysisModel)
        per_person = source.get("per_person") or []
        for person in per_person:
            if not isinstance(person, dict):
                continue
            # Match by contact_id or by name similarity
            pid = _clean_text(person.get("contact_id") or "")
            dname = _clean_text(person.get("display_name") or "")
            if pid != contact_id and contact_name.lower() not in dname.lower():
                continue

            label = dname or person.get("speaker_label", "")
            mins = person.get("minutes_spoken", 0)
            share = person.get("share_percent", 0)
            if mins or share:
                snippets.append(
                    f"[Analisi riunione] {label}: {mins:.1f} min parlati ({share:.0f}% del tempo totale)"
                )

            positions = person.get("positions") or []
            if positions:
                snippets.append(f"[Posizioni dichiarate] {label}: " + " | ".join(positions[:6]))

            opinions = person.get("opinion_analysis") or []
            if opinions:
                snippets.append(f"[Analisi opinioni] {label}: " + " | ".join(opinions[:6]))

            style = person.get("style_behavior") or []
            if style:
                snippets.append(f"[Stile/comportamento] {label}: " + " | ".join(style[:4]))

            influence = _clean_text(person.get("influence") or "")
            if influence and influence != "mixed":
                snippets.append(f"[Influenza osservata] {label}: {influence}")

            decision = _clean_text(person.get("decision_making_style") or "")
            if decision:
                snippets.append(f"[Stile decisionale] {label}: {decision}")

            problem = _clean_text(person.get("problem_solving_approach") or "")
            if problem:
                snippets.append(f"[Problem solving] {label}: {problem}")

        # General sentiment for context
        gs = source.get("general_sentiment")
        if isinstance(gs, dict) and gs.get("overall"):
            snippets.append(
                f"[Sentiment generale riunione] {gs.get('overall')} — {gs.get('tone', '')} — {gs.get('dynamics', '')}"
            )

    return snippets


def _build_meeting_content(contact_id: str, contact_name: str, meetings: List[Dict[str, Any]]) -> MeetingContent:
    mc = MeetingContent()

    for meeting in meetings:
        mc.meeting_count += 1
        title = _clean_text(meeting.get("title") or "Riunione")
        date = _clean_text(meeting.get("start_time") or "")
        main_topic = _clean_text(meeting.get("main_topic") or "")
        description = _clean_text(meeting.get("description") or "")
        transcription = _clean_text(meeting.get("transcription") or "")
        summary = _clean_text(
            meeting.get("transcription_summary") or meeting.get("ai_summary") or ""
        )
        diarized = meeting.get("transcription_diarized") or {}
        speaker_map = meeting.get("speaker_contact_map") or {}
        if not isinstance(speaker_map, dict):
            speaker_map = {}

        header = f"=== {title} ({date})"
        if main_topic:
            header += f" | Argomento: {main_topic}"
        header += " ==="

        context_parts = [header]
        if description:
            context_parts.append(f"Note riunione: {description}")
        if summary:
            context_parts.append(f"Riepilogo: {summary}")

        # Extract per-person analysis from pre-computed MeetingAnalysis data
        contact_analysis = meeting.get("contact_analysis") or {}
        general_analysis = meeting.get("general_analysis") or {}
        analysis_snips = _extract_per_person_analysis(
            contact_id, contact_name, contact_analysis, general_analysis
        )
        mc.analysis_snippets.extend(analysis_snips)

        # Document summaries
        for doc in meeting.get("documents") or []:
            if not isinstance(doc, dict):
                continue
            ad = doc.get("analysis_data") or {}
            doc_summary = _clean_text(
                ad.get("summary") or ad.get("text_summary") or ad.get("extracted_text") or ""
            )
            if doc_summary:
                fname = doc.get("file_name", "documento")
                context_parts.append(f"[Documento: {fname}] {doc_summary[:800]}")

        mc.other_content.extend(context_parts)

        # Extract direct quotes with timestamps (diarized data)
        quotes_before = len(mc.direct_quotes)
        utterances: List[Dict[str, Any]] = []
        if isinstance(diarized, dict):
            utterances = diarized.get("utterances") or []
            has_attribution = False

            for idx, u in enumerate(utterances):
                if not isinstance(u, dict):
                    continue
                assigned_cid = _get_speaker_for_utterance(u, idx, speaker_map)
                if not assigned_cid:
                    continue
                # Exact UUID match — never substring
                if assigned_cid != contact_id:
                    continue

                text = _clean_text(u.get("text") or "")
                if not text:
                    continue

                start_ms = u.get("start_ms", 0)
                timestamp = _ms_to_hms(int(start_ms)) if start_ms else ""
                quote = f"[{timestamp}] {contact_name}: {text}" if timestamp else f"{contact_name}: {text}"
                mc.direct_quotes.append(quote)
                has_attribution = True

            # If no attributed utterances but there's a global mapping, try to extract
            # by speaker_label that maps to this contact
            if not has_attribution and speaker_map:
                for spk, cid in speaker_map.items():
                    if not isinstance(cid, str) or cid != contact_id:
                        continue
                    if spk.startswith("__u__"):
                        continue  # skip per-utterance keys
                    # Collect all utterances for this speaker label
                    for idx, u in enumerate(utterances):
                        if not isinstance(u, dict):
                            continue
                        if _clean_text(u.get("speaker_label") or "") != spk:
                            continue
                        text = _clean_text(u.get("text") or "")
                        if not text:
                            continue
                        start_ms = u.get("start_ms", 0)
                        timestamp = _ms_to_hms(int(start_ms)) if start_ms else ""
                        quote = f"[{timestamp}] {contact_name} ({spk}): {text}" if timestamp else f"{contact_name} ({spk}): {text}"
                        mc.direct_quotes.append(quote)

        # If this meeting added no direct quotes, fall back to raw transcription for factual pass
        if len(mc.direct_quotes) == quotes_before and transcription:
            mc.other_content.append(f"[Trascrizione non diarizzata — {title}]:\n{transcription[:3000]}")

    return mc


# ── Merge logic ───────────────────────────────────────────────────────────────

def _is_empty(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict)):
        return len(v) == 0
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    return False


def _merge_into_base(base: Dict[str, Any], extracted: Dict[str, Any]) -> None:
    """Merge extracted into base in-place. AI only fills empty fields; manual edits win."""
    for key, val in extracted.items():
        if key in ("ai_sourced_keys", "legal_declarations"):
            continue
        if key not in base:
            continue
        if _is_empty(val):
            continue
        if isinstance(val, dict) and isinstance(base.get(key), dict):
            sub = dict(base[key])
            for sk, sv in val.items():
                if not _is_empty(sv) and _is_empty(sub.get(sk)):
                    sub[sk] = sv
            base[key] = sub
        elif _is_empty(base.get(key)):
            base[key] = val


def _compute_extraction_confidence(mc: MeetingContent) -> str:
    """Determine reliability of the extraction based on data quality."""
    if mc.meeting_count == 0:
        return "none"
    if mc.quote_count >= 10:
        return "high"
    if mc.quote_count >= 3:
        return "medium"
    if mc.quote_count > 0 or mc.analysis_snippets:
        return "low"
    return "none"


# ── Public API ────────────────────────────────────────────────────────────────

async def extract_contact_profile(
    contact_id: str,
    contact_name: str,
    meetings: List[Dict[str, Any]],
    existing_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Two-pass extraction:
    1. Factual pass — demographics, work, education, skills (all meeting content)
    2. Behavioral pass — opinions, sentiment, leadership (direct quotes only)
    Merges into existing profile; manual edits are never overwritten.
    """
    import copy
    base = copy.deepcopy(EMPTY_PROFILE_DATA)
    if existing_profile:
        for key, val in existing_profile.items():
            if key in base and not _is_empty(val):
                base[key] = val

    mc = _build_meeting_content(contact_id, contact_name, meetings)

    if mc.meeting_count == 0 or (not mc.direct_quotes and not mc.other_content):
        base["last_ai_extraction"] = datetime.now(timezone.utc).isoformat()
        base["extraction_confidence"] = "none"
        base["direct_quote_count"] = 0
        return base

    # If factual content is hitting the hard truncation ceiling it means older meetings
    # are being cut off anyway — rebuild with only the most recent ones to reduce noise
    # and avoid wasting tokens on history that won't fit.
    if len(mc.factual_text()) >= _FACTUAL_CEILING and mc.meeting_count > _HISTORY_FALLBACK:
        logger.info(
            "Contact %s: factual content ceiling hit (%d meetings) — rebuilding with last %d",
            contact_name, mc.meeting_count, _HISTORY_FALLBACK,
        )
        mc = _build_meeting_content(contact_id, contact_name, meetings[:_HISTORY_FALLBACK])

    ai_sourced: List[str] = list(base.get("ai_sourced_keys") or [])

    # ── Pass 1: Factual extraction ──────────────────────────────────────────
    factual_text = mc.factual_text()
    if factual_text.strip():
        factual_prompt = _FACTUAL_PROMPT.format(
            contact_name=contact_name,
            content=factual_text,
        )
        factual_result = await _openrouter_json(factual_prompt)
        if factual_result:
            new_sourced = factual_result.pop("ai_sourced_keys", []) or []
            _merge_into_base(base, factual_result)
            ai_sourced.extend(k for k in new_sourced if k not in ai_sourced)

    # ── Pass 2: Behavioral analysis (only when we have direct quotes) ──────
    if mc.quote_count > 0 or mc.analysis_snippets:
        quotes_text = mc.behavioral_text()
        analysis_text = mc.analysis_text()
        behavioral_prompt = _BEHAVIORAL_PROMPT.format(
            contact_name=contact_name,
            quote_count=mc.quote_count,
            direct_quotes=quotes_text if quotes_text else "(nessuna citazione diretta disponibile)",
            meeting_analysis=analysis_text if analysis_text else "(nessuna analisi pre-elaborata disponibile)",
        )
        behavioral_result = await _openrouter_json(behavioral_prompt)
        if behavioral_result:
            new_sourced = behavioral_result.pop("ai_sourced_keys", []) or []
            _merge_into_base(base, behavioral_result)
            ai_sourced.extend(k for k in new_sourced if k not in ai_sourced)

    # ── Update metadata ─────────────────────────────────────────────────────
    base["ai_sourced_keys"] = list(set(ai_sourced))
    base["last_ai_extraction"] = datetime.now(timezone.utc).isoformat()
    base["extraction_confidence"] = _compute_extraction_confidence(mc)
    base["direct_quote_count"] = mc.quote_count

    logger.info(
        "Contact %s extraction complete: confidence=%s quotes=%d meetings=%d",
        contact_name, base["extraction_confidence"], mc.quote_count, mc.meeting_count,
    )
    return base


async def prefill_questionnaire_with_ai(
    questionnaire: Dict[str, Any],
    contact_name: str,
    meetings: List[Dict[str, Any]],
    profile_data: Optional[Dict[str, Any]] = None,
    analysis_snippets: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    AI pre-fills questionnaire responses (Likert 1-5) from available context.
    Uses neutral (3) for any question without clear evidence.
    """
    questions = questionnaire.get("questions") or []
    if not questions:
        return {"responses": {}, "confidence": 0.0, "notes": "Nessuna domanda."}

    questions_text = "\n".join(
        f"ID:{q.get('id', i)} - {_clean_text(q.get('question') or q.get('text') or q.get('label') or '')}"
        for i, q in enumerate(questions)
    )

    context_parts: List[str] = []
    if profile_data:
        # Prioritize high-signal behavioral fields
        for key in (
            "ai_summary",
            "opinions_positions",
            "insights_notes",
            "strengths_skills",
            "risks_weaknesses",
            "personal_behavioral_identity",
            "motivations_goals",
            "emotions_wellbeing",
            "habits",
            "limitations_challenges",
        ):
            val = profile_data.get(key)
            if not _is_empty(val):
                context_parts.append(f"{key}: {json.dumps(val, ensure_ascii=False)[:600]}")

        # Confidence indicator so AI knows data quality
        conf = profile_data.get("extraction_confidence", "none")
        qcount = profile_data.get("direct_quote_count", 0)
        context_parts.append(f"[Qualità dati] confidence={conf}, citazioni_dirette={qcount}")

    # Include per-person analysis snippets from MeetingAnalysis (rich behavioral data)
    if analysis_snippets:
        for snip in analysis_snippets[:20]:
            context_parts.append(snip)

    # Meeting summaries and transcription excerpts (up to 6 meetings)
    for meeting in (meetings or [])[:6]:
        parts = []
        title = meeting.get("title", "")
        s = _clean_text(meeting.get("transcription_summary") or meeting.get("ai_summary") or "")
        transcript = _clean_text(meeting.get("transcription") or "")
        if s:
            parts.append(f"Riepilogo: {s[:600]}")
        elif transcript:
            parts.append(f"Trascrizione: {transcript[:600]}")
        if parts:
            context_parts.append(f"=== Riunione '{title}' ===\n" + "\n".join(parts))

    context = "\n".join(context_parts)
    if not context.strip():
        responses = {str(q.get("id", i)): 3 for i, q in enumerate(questions)}
        return {
            "responses": responses,
            "confidence": 0.1,
            "notes": "Dati insufficienti: valore neutro (3) assegnato a tutte le domande.",
        }
    if len(context) > 10000:
        context = context[:10000]

    prompt = _QUESTIONNAIRE_PREFILL_PROMPT.format(
        contact_name=contact_name,
        context=context,
        questionnaire_name=questionnaire.get("name", ""),
        questions_text=questions_text,
    )
    result = await _openrouter_json(prompt)
    if not result:
        responses = {str(q.get("id", i)): 3 for i, q in enumerate(questions)}
        return {"responses": responses, "confidence": 0.1, "notes": "AI non disponibile."}
    return result
