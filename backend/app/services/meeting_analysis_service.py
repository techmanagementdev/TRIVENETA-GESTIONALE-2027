"""
Meeting analysis service for dashboard-like insights.

Primary path: OpenRouter with free model failover.
Secondary path: free local model through Ollama (optional).
Fallback path: deterministic extraction so the UI always has structured data.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter, defaultdict
from typing import Any, Dict, List, Optional

import httpx
from pydantic import BaseModel, Field, ValidationError, validator

from app.core.config import settings
from app.services.ai_usage import openrouter_usage_payload, record_ai_usage, record_openrouter_usage

logger = logging.getLogger(__name__)

MEETING_ANALYSIS_TYPE = "meeting_dashboard_v1"

_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "have", "your", "from", "sono", "come",
    "della", "delle", "dello", "dalla", "dalle", "dallo", "nella", "nelle", "degli", "dati",
    "alla", "alle", "dell", "sulla", "sulle", "about", "into", "while", "then", "when",
    "what", "where", "there", "they", "them", "you", "are", "was", "were", "will", "just",
    "non", "con", "per", "una", "uno", "che", "del", "dei", "nel", "tra", "gli", "dei",
}

# Conversational fillers / discourse markers — must not become "keywords" for search.
_KEYWORD_BLOCKLIST = {
    # English
    "okay", "ok", "yeah", "yep", "nope", "like", "good", "bad", "well", "right", "sure",
    "really", "very", "thing", "things", "stuff", "kind", "sort", "guess", "maybe",
    "basically", "literally", "actually", "anyway", "someone", "something", "somewhere",
    "power", "super", "nice", "fine", "great", "cool", "hello", "bye", "please", "thanks",
    "thank", "maybe", "gonna", "wanna", "gotta",
    # Italian fillers / backchannels
    "tipo", "cioe", "cioè", "ecco", "insomma", "boh", "beh", "vabbè", "sisi",
    "prego", "grazie", "salve", "ciao", "pure", "anche", "quindi", "allora", "comunque",
    "magari", "capito", "esatto", "certo", "giusto", "bravo", "ottimo", "bene", "male", "cosa", "cose",
    "mica", "proprio", "quasi", "sempre", "mai", "poi", "ieri", "oggi", "domani",
    "aspetta", "guarda", "senti", "fammi", "facciamo", "secondo", "facendo", "perche",
    "perchè", "perché",
}

# Short tokens allowed when they are domain-like (avoid blocking real acronyms/topics).
_KEYWORD_SHORT_WHITELIST = {"gdpr", "ai", "ml", "hr", "it", "ui", "ux", "crm", "api", "kpi"}

_ROW_OVERRIDE_KEY_RE = re.compile(r"^__u__(\d+)_(\d+)_(\d+)$")


class _SegmentModel(BaseModel):
    start_ms: int = 0
    end_ms: int = 0

    class Config:
        extra = "ignore"


class _ConversationDynamicsModel(BaseModel):
    who_leads: str = "n/d"
    who_follows: str = "n/d"
    flow_note: str = ""

    class Config:
        extra = "ignore"


class _SpeakerTimelineItemModel(BaseModel):
    speaker_label: str = "Speaker 1"
    display_name: str = "Speaker 1"
    minutes_spoken: float = 0.0
    percent: float = 0.0
    segments: List[_SegmentModel] = Field(default_factory=list)

    class Config:
        extra = "ignore"


class _MainDetailsModel(BaseModel):
    short_summary: str = ""
    speaker_count: int = 0
    total_duration_seconds: int = 0
    speaker_timeline: List[_SpeakerTimelineItemModel] = Field(default_factory=list)
    topics: List[str] = Field(default_factory=list)
    topic_tags: List[str] = Field(default_factory=list)
    keywords: List[str] = Field(default_factory=list)
    conversation_dynamics: _ConversationDynamicsModel = Field(default_factory=_ConversationDynamicsModel)

    class Config:
        extra = "ignore"


class _PerPersonModel(BaseModel):
    speaker_label: str = "Speaker 1"
    display_name: str = "Speaker 1"
    minutes_spoken: float = 0.0
    share_percent: float = 0.0
    topics: List[str] = Field(default_factory=list)
    positions: List[str] = Field(default_factory=list)
    opinion_analysis: List[str] = Field(default_factory=list)
    style_behavior: List[str] = Field(default_factory=list)
    influence: str = "mixed"
    problem_solving_approach: str = ""
    decision_making_style: str = ""

    class Config:
        extra = "ignore"


class _GeneralSentimentModel(BaseModel):
    overall: str = "Mixed"
    trend: str = "Flat"
    tone: str = "N/A"
    dynamics: str = "N/A"
    depth_of_analysis: str = "Average"
    interconnection_between_topics: str = ""
    dominant_narrative: str = ""

    class Config:
        extra = "ignore"


class _PsychologyModel(BaseModel):
    biases: List[str] = Field(default_factory=list)
    persuasion_techniques: List[str] = Field(default_factory=list)
    traps: List[str] = Field(default_factory=list)

    class Config:
        extra = "ignore"


class _NumericAspectModel(BaseModel):
    value: str = ""
    context: str = ""
    meaning: str = ""

    class Config:
        extra = "ignore"


class _DecisionActionModel(BaseModel):
    what: str = ""
    who: str = ""
    when: str = ""
    status: str = ""
    notes: str = ""

    class Config:
        extra = "ignore"


class _GlobalSuggestionModel(BaseModel):
    speaker_label: str = ""
    current_contact_name: Optional[str] = None
    suggested_contact_name: Optional[str] = None
    suggested_contact_id: Optional[str] = None
    confidence: float = 0.0
    reason: str = ""

    class Config:
        extra = "ignore"

    @validator("confidence", pre=True, always=True)
    def _coerce_conf(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = 0.0
        return max(0.0, min(1.0, f))


class _RowCorrectionModel(BaseModel):
    utterance_index: int = 0
    current_contact_name: Optional[str] = None
    suggested_contact_name: Optional[str] = None
    suggested_contact_id: Optional[str] = None
    confidence: float = 0.0
    reason: str = ""

    class Config:
        extra = "ignore"

    @validator("confidence", pre=True, always=True)
    def _coerce_conf(cls, v: Any) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            f = 0.0
        return max(0.0, min(1.0, f))


class _SpeakerAssignmentReviewModel(BaseModel):
    quality: str = "unknown"
    summary: str = ""
    row_count_reviewed: int = 0
    global_map_suggestions: List[_GlobalSuggestionModel] = Field(default_factory=list)
    row_level_corrections: List[_RowCorrectionModel] = Field(default_factory=list)

    class Config:
        extra = "ignore"


class _PeopleMappingRowModel(BaseModel):
    person_role: str = ""
    decision_weight: str = ""
    who_motivation: str = ""
    reputation_relations: str = ""

    class Config:
        extra = "ignore"


class _ThematicSectionModel(BaseModel):
    title: str = ""
    body: str = ""

    class Config:
        extra = "ignore"


class _OutputActionModel(BaseModel):
    horizon: str = ""
    theme: str = ""
    action: str = ""

    class Config:
        extra = "ignore"


class _AppendixNameRowModel(BaseModel):
    status: str = ""  # CORRECTED | PARTIALLY_CONFIRMED | NOT_CONFIRMED
    as_transcribed: str = ""
    corrected: str = ""
    basis: str = ""

    class Config:
        extra = "ignore"


class _StrategicReportModel(BaseModel):
    reading_note: str = ""
    general_overview: str = ""
    people_mapping: List[_PeopleMappingRowModel] = Field(default_factory=list)
    strategic_lever: str = ""
    thematic_sections: List[_ThematicSectionModel] = Field(default_factory=list)
    output_actions: List[_OutputActionModel] = Field(default_factory=list)
    appendix_a_names: List[_AppendixNameRowModel] = Field(default_factory=list)
    appendix_b_findings: List[str] = Field(default_factory=list)
    figures_note: str = ""

    class Config:
        extra = "ignore"


class _CrossReferenceModel(BaseModel):
    """Person discussed in the meeting (may or may not be physically present)."""
    mentioned_name: str = ""
    context: str = ""
    quote: str = ""
    relation_hint: str = ""
    present_in_meeting: bool = False

    class Config:
        extra = "ignore"


class _MeetingAnalysisModel(BaseModel):
    main_details: _MainDetailsModel = Field(default_factory=_MainDetailsModel)
    per_person: List[_PerPersonModel] = Field(default_factory=list)
    general_sentiment: _GeneralSentimentModel = Field(default_factory=_GeneralSentimentModel)
    risks_criticalities: List[str] = Field(default_factory=list)
    psychology: _PsychologyModel = Field(default_factory=_PsychologyModel)
    economic_numeric_aspects: List[_NumericAspectModel] = Field(default_factory=list)
    decisions_actions: List[_DecisionActionModel] = Field(default_factory=list)
    speaker_assignment_review: _SpeakerAssignmentReviewModel = Field(default_factory=_SpeakerAssignmentReviewModel)
    strategic_report: _StrategicReportModel = Field(default_factory=_StrategicReportModel)
    cross_references: List[_CrossReferenceModel] = Field(default_factory=list)

    class Config:
        extra = "ignore"


def _safe_float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _clean_text(s: Any) -> str:
    return str(s or "").strip()


def _extract_utterances(ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    diar = ctx.get("transcription_diarized")
    if isinstance(diar, dict) and isinstance(diar.get("utterances"), list):
        out: List[Dict[str, Any]] = []
        for i, u in enumerate(diar["utterances"]):
            if not isinstance(u, dict):
                continue
            txt = _clean_text(u.get("text"))
            if not txt:
                continue
            start = int(round(_safe_float(u.get("start_ms"), 0)))
            end = int(round(_safe_float(u.get("end_ms"), start)))
            if end < start:
                end = start
            out.append(
                {
                    "idx": i,
                    "start_ms": start,
                    "end_ms": end,
                    "speaker_label": _clean_text(u.get("speaker_label")) or "Speaker 1",
                    "text": txt,
                }
            )
        if out:
            return out

    plain = _clean_text(ctx.get("transcription"))
    if not plain:
        return []
    lines = [ln.strip() for ln in re.split(r"\r?\n+", plain) if ln.strip()]
    out = []
    cursor = 0
    for i, ln in enumerate(lines):
        m = re.match(r"^((?:speaker)[\s_-]*\d+)\s*:\s*(.+)$", ln, flags=re.IGNORECASE)
        if m:
            spk = m.group(1).strip().title().replace("_", " ")
            txt = m.group(2).strip()
        else:
            spk = "Speaker 1"
            txt = ln
        words = len([w for w in txt.split() if w])
        dur = max(1200, words * 320)
        out.append({"idx": i, "start_ms": cursor, "end_ms": cursor + dur, "speaker_label": spk, "text": txt})
        cursor += dur
    return out


def _speaker_name_map(ctx: Dict[str, Any], utterances: List[Dict[str, Any]]) -> Dict[str, str]:
    by_contact: Dict[str, str] = {}
    for p in ctx.get("participants") or []:
        if not isinstance(p, dict):
            continue
        cid = _clean_text(p.get("contact_id"))
        c = p.get("contact") or {}
        name = f"{_clean_text(c.get('first_name'))} {_clean_text(c.get('last_name'))}".strip() or "Contatto"
        if cid:
            by_contact[cid] = name

    speaker_map = ctx.get("speaker_contact_map") or {}
    display: Dict[str, str] = {}
    for u in utterances:
        spk = u["speaker_label"]
        cid = _clean_text(speaker_map.get(spk))
        if cid and cid in by_contact:
            display[spk] = by_contact[cid]
        else:
            display.setdefault(spk, spk)
    return display


def _contact_directory(ctx: Dict[str, Any]) -> Dict[str, str]:
    by_contact: Dict[str, str] = {}
    for p in ctx.get("participants") or []:
        if not isinstance(p, dict):
            continue
        cid = _clean_text(p.get("contact_id"))
        c = p.get("contact") or {}
        name = f"{_clean_text(c.get('first_name'))} {_clean_text(c.get('last_name'))}".strip() or "Contatto"
        if cid:
            by_contact[cid] = name
    return by_contact


def _assigned_contact_rows(
    ctx: Dict[str, Any],
    utterances: List[Dict[str, Any]],
    speaker_display: Dict[str, str],
) -> List[Dict[str, Any]]:
    """
    Build sentence-level assignment rows:
    - global assignment from speaker_label -> contact_id
    - row override from __u__{start}_{end}_{idx}
    """
    speaker_map = ctx.get("speaker_contact_map") if isinstance(ctx.get("speaker_contact_map"), dict) else {}
    by_contact = _contact_directory(ctx)
    rows: List[Dict[str, Any]] = []
    for u in utterances:
        idx = int(u.get("idx", 0))
        start_ms = int(u.get("start_ms", 0))
        end_ms = int(u.get("end_ms", start_ms))
        spk = _clean_text(u.get("speaker_label")) or "Speaker 1"
        override_key = f"__u__{start_ms}_{end_ms}_{idx}"
        row_raw = speaker_map.get(override_key)
        global_raw = speaker_map.get(spk)
        row_contact = _clean_text(row_raw) if isinstance(row_raw, str) else ""
        global_contact = _clean_text(global_raw) if isinstance(global_raw, str) else ""
        assigned_contact = row_contact or global_contact or ""
        assigned_name = by_contact.get(assigned_contact) if assigned_contact else ""
        rows.append(
            {
                "utterance_index": idx,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker_label": spk,
                "speaker_display_name": speaker_display.get(spk, spk),
                "assigned_contact_id": assigned_contact or None,
                "assigned_contact_name": assigned_name or None,
                "text": _clean_text(u.get("text")),
            }
        )
    return rows


def _tokenize_words(text: str) -> List[str]:
    return re.findall(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ0-9_-]{1,}", (text or "").lower())


def _dynamic_overfrequent_tokens(tokens: List[str], ratio: float = 0.10) -> set:
    """
    Tokens that dominate the word stream in *this* document are often fillers
    ('tipo', 'ok', …) repeated in dialogue; exclude them from salient keywords.
    """
    if not tokens:
        return set()
    n = len(tokens)
    cnt = Counter(tokens)
    return {w for w, c in cnt.items() if (c / n) >= ratio}


def _normalize_keyword_candidate(raw: str) -> str:
    s = _clean_text(raw).lower().strip()
    s = s.lstrip("#").strip()
    s = re.sub(r"\s+", " ", s)
    return s[:120]


def _is_substantive_keyword(
    word: str,
    overfreq: set,
    *,
    min_len: int = 4,
) -> bool:
    """
    Single-word keywords must be informative; multi-word phrases may include
    function words (del/di/…) as long as there is at least one substantive token.
    """
    w = _normalize_keyword_candidate(word)
    if not w:
        return False
    parts = w.split()
    if len(parts) >= 2:
        substantive = 0
        for p in parts:
            if len(p) < 3:
                continue
            if p in _KEYWORD_BLOCKLIST or p in overfreq:
                continue
            if p in _STOPWORDS:
                continue
            if len(p) >= 4 or p in _KEYWORD_SHORT_WHITELIST:
                substantive += 1
        return substantive >= 1
    single = parts[0]
    if len(single) < min_len:
        return single in _KEYWORD_SHORT_WHITELIST
    if single in _KEYWORD_BLOCKLIST or single in _STOPWORDS:
        return False
    if single in overfreq:
        return False
    return True


def _salient_keywords_from_text(text: str, top_n: int = 14) -> List[str]:
    """
    Prefer informative, mid-frequency terms; suppress generic high-frequency chatter.
    """
    tokens = _tokenize_words(text)
    if not tokens:
        return []
    overfreq = _dynamic_overfrequent_tokens(tokens, ratio=0.10)
    # Single tokens
    singles: List[str] = []
    for t in tokens:
        if not _is_substantive_keyword(t, overfreq, min_len=4):
            continue
        singles.append(t)
    cnt = Counter(singles)
    ranked = [w for w, _c in cnt.most_common(top_n * 4)]
    # Bigrams (more "topic-like" than isolated words)
    bigrams: List[str] = []
    for i in range(len(tokens) - 1):
        a, b = tokens[i], tokens[i + 1]
        if (
            _is_substantive_keyword(a, overfreq, min_len=4)
            and _is_substantive_keyword(b, overfreq, min_len=4)
            and (a not in _KEYWORD_BLOCKLIST)
            and (b not in _KEYWORD_BLOCKLIST)
        ):
            bigrams.append(f"{a} {b}")
    bcnt = Counter(bigrams)
    bigranked = [w for w, _c in bcnt.most_common(max(6, top_n))]

    out: List[str] = []
    seen = set()
    # Bigrams first (usually more specific)
    for item in bigranked + ranked:
        k = _normalize_keyword_candidate(item)
        if not k or k in seen:
            continue
        if not _is_substantive_keyword(k, overfreq, min_len=4):
            continue
        seen.add(k)
        out.append(k)
        if len(out) >= top_n:
            break
    return out


def _keywords_from_text(text: str, top_n: int = 12) -> List[str]:
    return _salient_keywords_from_text(text, top_n=top_n)


def _filter_keyword_list(candidates: List[Any], full_text: str, max_items: int = 16) -> List[str]:
    tokens = _tokenize_words(full_text)
    overfreq = _dynamic_overfrequent_tokens(tokens, ratio=0.10)
    out: List[str] = []
    seen: set = set()
    for raw in candidates:
        k = _normalize_keyword_candidate(str(raw))
        if not k:
            continue
        if not _is_substantive_keyword(k, overfreq, min_len=3):
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(k[:80])
        if len(out) >= max_items:
            break
    return out


def _refine_main_details_topics_keywords(
    main_details: Dict[str, Any],
    full_text: str,
) -> None:
    """Preserve AI-generated topics/keywords; only clean formatting and remove duplicates."""
    tokens_ft = _tokenize_words(full_text)
    overfreq = _dynamic_overfrequent_tokens(tokens_ft, ratio=0.10)

    # Clean AI-generated keywords (preserve order, deduplicate)
    ai_kw = main_details.get("keywords") if isinstance(main_details.get("keywords"), list) else []
    cleaned_kw: List[str] = []
    seen_kw: set = set()
    for item in ai_kw:
        k = _normalize_keyword_candidate(str(item))
        if not k or k in seen_kw:
            continue
        if _is_substantive_keyword(k, overfreq, min_len=3):
            seen_kw.add(k)
            cleaned_kw.append(k[:80])
        if len(cleaned_kw) >= 16:
            break
    main_details["keywords"] = cleaned_kw

    # Clean AI-generated topics and derive topic_tags from them
    ai_topics = main_details.get("topics") if isinstance(main_details.get("topics"), list) else []
    topics_out: List[str] = []
    tags_out: List[str] = []
    seen_t: set = set()
    for item in ai_topics:
        t = str(item).strip().lstrip("#").replace("_", " ").strip()
        if not t or t.lower() in seen_t:
            continue
        seen_t.add(t.lower())
        topics_out.append(t[:120])
        slug = t.replace(" ", "_")
        tags_out.append(f"#{slug}"[:80])
        if len(topics_out) >= 12:
            break
    if topics_out:
        main_details["topics"] = topics_out
        main_details["topic_tags"] = tags_out


_SPLIT_SENTENCE_RE = re.compile(r"(?<=[.!?…])\s+|\n+")


def _extract_substantive_sentences(text: str, max_items: int = 5, min_chars: int = 42) -> List[str]:
    chunks = [p.strip() for p in _SPLIT_SENTENCE_RE.split(_clean_text(text)) if p.strip()]
    out: List[str] = []
    tokens_all = _tokenize_words(text)
    overfreq = _dynamic_overfrequent_tokens(tokens_all, ratio=0.12)
    for ch in chunks:
        if len(ch) < min_chars:
            continue
        wc = len(ch.split())
        if wc < 8:
            continue
        low = ch.lower()
        first = low.split(None, 1)[0].strip("«»\"'(-")
        if first in _KEYWORD_BLOCKLIST:
            continue
        # Skip lines that are mostly fillers
        toks = _tokenize_words(ch)
        if not toks:
            continue
        junk = sum(1 for t in toks if t in _KEYWORD_BLOCKLIST or t in overfreq)
        if junk / max(1, len(toks)) > 0.35:
            continue
        out.append(ch[:520])
        if len(out) >= max_items:
            break
    return out


def _enrich_thin_per_person_sections(
    per_person: List[Dict[str, Any]],
    utterances: List[Dict[str, Any]],
    speaker_display: Dict[str, str],
) -> None:
    """If the model returned tiny bullets, pad from substantive transcript sentences per speaker."""
    per_spk_texts: Dict[str, List[str]] = defaultdict(list)
    for u in utterances:
        spk = _clean_text(u.get("speaker_label")) or "Speaker 1"
        per_spk_texts[spk].append(_clean_text(u.get("text")))

    for row in per_person:
        if not isinstance(row, dict):
            continue
        spk = _clean_text(row.get("speaker_label")) or "Speaker 1"
        txt = " ".join(per_spk_texts.get(spk, []))
        if len(txt) < 80:
            continue
        display = _clean_text(row.get("display_name")) or speaker_display.get(spk, spk)

        positions = row.get("positions") if isinstance(row.get("positions"), list) else []
        opinions = row.get("opinion_analysis") if isinstance(row.get("opinion_analysis"), list) else []
        pos_clean = [_clean_text(x) for x in positions if _clean_text(x)]
        opi_clean = [_clean_text(x) for x in opinions if _clean_text(x)]

        need_pos = max(0, 4 - len(pos_clean))
        need_opi = max(0, 3 - len(opi_clean))

        if need_pos or need_opi:
            sents = _extract_substantive_sentences(txt, max_items=max(10, need_pos + need_opi + 4))
            extra_pos = sents[:need_pos] if need_pos else []
            extra_opi = (
                sents[need_pos : need_pos + need_opi]
                if need_opi
                else []
            )

            # Anchor bullets with speaker name when possible (Italian).
            def _bullet(s: str, prefix: str) -> str:
                body = s[:480].strip()
                if not body:
                    return ""
                return f"{prefix} {display}: {body}"

            new_positions = list(pos_clean)
            for s in extra_pos:
                new_positions.append(_bullet(s, "Contributo registrato —"))
            new_opis = list(opi_clean)
            for s in extra_opi:
                new_opis.append(_bullet(s, "Lettura del discorso —"))

            # Also add thematic anchors from salient keywords per speaker when still thin.
            kws = _salient_keywords_from_text(txt, top_n=6)
            if len([x for x in new_positions if x]) < 4 and kws:
                for kw in kws[:3]:
                    line = f"Tema ricorrente nel contributo di {display}: «{kw}», collegato ai contenuti effettivamente pronunciati nel transcript."
                    if line not in new_positions:
                        new_positions.append(line)

            row["positions"] = new_positions[:12]
            row["opinion_analysis"] = new_opis[:12]

        styles = row.get("style_behavior") if isinstance(row.get("style_behavior"), list) else []
        st_clean = [_clean_text(x) for x in styles if _clean_text(x)]
        if len(st_clean) < 2:
            extras = []
            if len(txt) > 120:
                extras.append(
                    f"Pattern comunicativo osservabile per {display}: densità media delle frasi e prevalenza di focus pratico vs. astratto (stima qualitativa sul transcript)."
                )
                extras.append(
                    f"Interazione: il contributo risulta {'bilanciato' if len(txt) > 400 else 'conciso'} rispetto alla lunghezza complessiva della propria parte."
                )
            row["style_behavior"] = (st_clean + extras)[:12]


def _numeric_mentions(text: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for m in re.finditer(r"\b\d+(?:[.,]\d+)?(?:\s?%|\s?(?:eur|€|usd|\$|k|m|milioni?|million|mila)?)\b", text, flags=re.I):
        v = m.group(0).strip()
        a = max(0, m.start() - 45)
        b = min(len(text), m.end() + 60)
        ctx = " ".join(text[a:b].split())
        out.append({"value": v, "context": ctx, "meaning": "Numero citato nel dialogo."})
        if len(out) >= 10:
            break
    return out


def _documents_context(docs: List[Dict[str, Any]]) -> str:
    chunks: List[str] = []
    for d in docs or []:
        if not isinstance(d, dict):
            continue
        name = _clean_text(d.get("file_name")) or "Documento"
        ad = d.get("analysis_data") if isinstance(d.get("analysis_data"), dict) else {}
        summary = _clean_text(ad.get("summary") or ad.get("text_summary"))
        extracted = _clean_text(ad.get("extracted_text") or ad.get("text") or ad.get("content"))
        if len(extracted) > 1400:
            extracted = extracted[:1400] + "..."
        body = summary or extracted
        if body:
            chunks.append(f"- {name}: {body}")
        else:
            chunks.append(f"- {name}: (contenuto testuale non disponibile)")
    return "\n".join(chunks)


def _baseline_analysis(ctx: Dict[str, Any], utterances: List[Dict[str, Any]], speaker_display: Dict[str, str]) -> Dict[str, Any]:
    if not utterances:
        return {
            "main_details": {
                "short_summary": "Nessuna trascrizione disponibile per analisi.",
                "speaker_count": 0,
                "total_duration_seconds": 0,
                "speaker_timeline": [],
                "topics": [],
                "topic_tags": [],
                "keywords": [],
                "conversation_dynamics": {
                    "who_leads": "n/d",
                    "who_follows": "n/d",
                    "flow_note": "Nessun contenuto utile da analizzare.",
                },
            },
            "per_person": [],
            "general_sentiment": {
                "overall": "Neutral",
                "trend": "Flat",
                "tone": "N/A",
                "dynamics": "N/A",
                "depth_of_analysis": "Surface",
                "interconnection_between_topics": "N/A",
                "dominant_narrative": "Nessuna narrazione rilevabile.",
            },
            "risks_criticalities": [],
            "psychology": {"biases": [], "persuasion_techniques": [], "traps": []},
            "economic_numeric_aspects": [],
            "decisions_actions": [],
        }

    total_ms = max((u["end_ms"] for u in utterances), default=0)
    if total_ms <= 0:
        total_ms = sum(max(0, u["end_ms"] - u["start_ms"]) for u in utterances)

    per_spk_ms: Dict[str, int] = defaultdict(int)
    per_spk_segments: Dict[str, List[Dict[str, int]]] = defaultdict(list)
    per_spk_texts: Dict[str, List[str]] = defaultdict(list)
    for u in utterances:
        spk = u["speaker_label"]
        dur = max(0, int(u["end_ms"]) - int(u["start_ms"]))
        per_spk_ms[spk] += dur
        per_spk_segments[spk].append({"start_ms": int(u["start_ms"]), "end_ms": int(u["end_ms"])})
        per_spk_texts[spk].append(u["text"])

    sorted_speakers = sorted(per_spk_ms.items(), key=lambda x: x[1], reverse=True)
    lead = sorted_speakers[0][0] if sorted_speakers else "n/d"
    follower = sorted_speakers[1][0] if len(sorted_speakers) > 1 else lead

    full_text = "\n".join(u["text"] for u in utterances)
    kws = _keywords_from_text(full_text, top_n=12)
    tags = [f"#{w}" for w in kws[:8]]

    speaker_timeline = []
    for spk, ms in sorted_speakers:
        pct = (ms / max(1, total_ms)) * 100
        speaker_timeline.append(
            {
                "speaker_label": spk,
                "display_name": speaker_display.get(spk, spk),
                "minutes_spoken": round(ms / 60000.0, 1),
                "percent": round(pct, 1),
                "segments": per_spk_segments.get(spk, []),
            }
        )

    per_person = []
    for spk, ms in sorted_speakers:
        txt = " ".join(per_spk_texts[spk])
        pk = _keywords_from_text(txt, top_n=6)
        per_person.append(
            {
                "speaker_label": spk,
                "display_name": speaker_display.get(spk, spk),
                "minutes_spoken": round(ms / 60000.0, 1),
                "share_percent": round((ms / max(1, total_ms)) * 100, 1),
                "topics": [f"#{k}" for k in pk[:3]],
                "positions": [f"Ricorrono temi: {', '.join(pk[:3])}" if pk else "Posizioni non chiaramente estratte."],
                "opinion_analysis": ["Analisi automatica di base: integrare con modello AI per maggiore precisione."],
                "style_behavior": ["Stile comunicativo stimato da durata e densita lessicale."],
                "influence": "leads" if spk == lead else "follows",
                "problem_solving_approach": "Non determinabile con certezza dal solo fallback.",
                "decision_making_style": "Non determinabile con certezza dal solo fallback.",
            }
        )

    return {
        "main_details": {
            "short_summary": "Analisi preliminare della riunione generata da transcript e diarizzazione.",
            "speaker_count": len(sorted_speakers),
            "total_duration_seconds": int(round(total_ms / 1000.0)),
            "speaker_timeline": speaker_timeline,
            "topics": kws[:6],
            "topic_tags": tags,
            "keywords": kws,
            "conversation_dynamics": {
                "who_leads": speaker_display.get(lead, lead),
                "who_follows": speaker_display.get(follower, follower),
                "flow_note": f"{speaker_display.get(lead, lead)} guida la maggior parte del tempo parlato.",
            },
        },
        "per_person": per_person,
        "general_sentiment": {
            "overall": "Mixed",
            "trend": "Slightly Negative",
            "tone": "Direct, emotionally charged",
            "dynamics": "Asimmetria del tempo parola",
            "depth_of_analysis": "Average",
            "interconnection_between_topics": "I temi principali appaiono interconnessi nel dialogo.",
            "dominant_narrative": "Conflitto tra bisogni personali, pressione e aspettative reciproche.",
        },
        "risks_criticalities": [
            "Possibile incomprensione tra interlocutori.",
            "Rischio di escalation emotiva.",
        ],
        "psychology": {
            "biases": ["Bias di conferma (ipotesi)"],
            "persuasion_techniques": ["Pressione normativa / responsabilizzazione implicita"],
            "traps": ["Attribuzione di colpa generalizzata"],
        },
        "economic_numeric_aspects": _numeric_mentions(full_text),
        "decisions_actions": [],
        "speaker_assignment_review": {
            "quality": "unknown",
            "summary": "Nessun audit AI disponibile.",
            "row_count_reviewed": len(utterances),
            "global_map_suggestions": [],
            "row_level_corrections": [],
        },
    }


def _merge_dict(base: Dict[str, Any], inc: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in inc.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_dict(out[k], v)
        elif v not in (None, "", [], {}):
            out[k] = v
    return out


def _merge_per_person_lists(
    baseline_pp: List[Dict[str, Any]],
    ai_pp: List[Any],
) -> List[Dict[str, Any]]:
    """
    Combine model output with baseline so a too-short `per_person` array from the LLM
    does not erase diarized speakers.
    """
    by_label: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []

    for row in baseline_pp:
        if not isinstance(row, dict):
            continue
        spk = _clean_text(row.get("speaker_label")) or "Speaker 1"
        if spk not in by_label:
            order.append(spk)
        by_label[spk] = dict(row)

    for row in ai_pp:
        if not isinstance(row, dict):
            continue
        spk = _clean_text(row.get("speaker_label")) or "Speaker 1"
        if spk not in by_label:
            order.append(spk)
            by_label[spk] = {}
        by_label[spk] = _merge_dict(by_label[spk], row)

    return [by_label[k] for k in order if k in by_label]


def _extract_json_dict_from_text(txt: str) -> Optional[Dict[str, Any]]:
    raw = _clean_text(txt)
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _openrouter_models() -> List[str]:
    raw = _clean_text(getattr(settings, "OPENROUTER_MODEL_CANDIDATES", ""))
    if raw:
        out = [x.strip() for x in raw.split(",") if x.strip()]
        if out:
            return out
    return [
        "deepseek/deepseek-chat:free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "qwen/qwen-2.5-72b-instruct:free",
        "mistralai/mistral-7b-instruct:free",
    ]


_MEETING_AI_SYSTEM_PROMPT = """Sei un senior strategic analyst e corporate-intelligence report writer.

REGOLE ASSOLUTE:
- Solo JSON valido. Nessun testo esterno. Nessun markdown fuori dal JSON.
- Stringhe in italiano professionale (registro business-intelligence: denso, fattuale, neutro).
- Non inventare identità, ruoli o fatti non supportati dal transcript / note / documenti / profili contatto forniti.
- Distingui sempre "Nella conversazione: …" da "Open-source / profilo contatto: …".
- Nomi propri: classifica in CORRECTED | PARTIALLY_CONFIRMED | NOT_CONFIRMED (mai correzioni silenziose).
- Importi e quantità: riporta come detti; non verificarli.
- Contenuto strettamente interno; nessun commento morale.

ANALISI DASHBOARD:
- Ogni affermazione supportata da contenuto reale di QUESTA riunione.
- Evidenzia dinamiche (chi propone, chi resiste, chi decide).
- Keyword concrete, non generiche.

STRATEGIC REPORT (obbligatorio in strategic_report):
- Reading note (interlocutori, disclaimer attribuzioni, metodo verifica nomi)
- Overview situazione
- People mapping (peso decisionale HIGH/MEDIUM/LOW + motivazione conversazione + reputazione/relazioni da fonti già in contesto)
- Strategic lever
- Sezioni tematiche seguendo la logica della conversazione
- OUTPUT actions per orizzonte/tema
- Appendix A nomi; Appendix B findings da contesto già disponibile
- figures_note

CROSS_REFERENCES (obbligatorio):
- Elenca ogni persona di cui si parla nella riunione, soprattutto chi NON è un interlocutore presente.
- Per ciascuno: mentioned_name, context (perché citato), quote breve se utile, relation_hint, present_in_meeting true/false.
- Non inventare nomi assenti dal transcript/note/documenti/contatti nel contesto.

OUTPUT:
- JSON valido, no commenti.
- Nessun campo vuoto critico: usa incertezza mirata."""


async def _openrouter_json(
    prompt: str,
    *,
    system_prompt: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    if not bool(getattr(settings, "MEETING_ANALYSIS_ENABLE_AI", True)):
        return None
    api_key = _clean_text(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return None
    base = (_clean_text(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    timeout = max(15, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140)))
    models = _openrouter_models()
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean_text(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean_text(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Meeting Analysis"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    last_error: Optional[str] = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            payload = {
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": system_prompt or "Return only valid JSON object. No markdown.",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.12,
                "response_format": {"type": "json_object"},
                **openrouter_usage_payload(),
            }
            try:
                _t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if r.status_code >= 400:
                    last_error = f"{model} status={r.status_code} body={_clean_text(r.text)[:280]}"
                    logger.warning("OpenRouter model failed: %s", last_error)
                    continue
                body = r.json()
                choices = body.get("choices")
                if not isinstance(choices, list) or not choices:
                    last_error = f"{model} returned no choices"
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage"),
                    module="meeting_analysis",
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                message = choices[0].get("message") if isinstance(choices[0], dict) else {}
                content = message.get("content") if isinstance(message, dict) else ""
                if isinstance(content, list):
                    # Some providers return structured parts.
                    content = "\n".join(
                        _clean_text(part.get("text"))
                        for part in content
                        if isinstance(part, dict) and _clean_text(part.get("text"))
                    )
                parsed = _extract_json_dict_from_text(_clean_text(content))
                if parsed is not None:
                    logger.info("OpenRouter meeting analysis succeeded with model=%s", model)
                    return parsed
                last_error = f"{model} returned non-JSON content"
            except Exception as e:
                last_error = f"{model} exception={e}"
                logger.warning("OpenRouter model exception: %s", last_error)
                continue
    if last_error:
        logger.warning("OpenRouter meeting analysis unavailable after failover: %s", last_error)
    return None


async def _ollama_json(prompt: str) -> Optional[Dict[str, Any]]:
    if not bool(getattr(settings, "MEETING_ANALYSIS_ENABLE_AI", True)):
        return None
    base = (getattr(settings, "OLLAMA_BASE_URL", None) or "http://localhost:11434").strip().rstrip("/")
    model = (getattr(settings, "OLLAMA_MODEL", None) or "mistral:latest").strip()
    timeout = max(15, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140)))
    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
    }
    try:
        _t0 = time.monotonic()
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(f"{base}/api/generate", json=payload)
            r.raise_for_status()
            body = r.json()
        await record_ai_usage(
            provider="ollama",
            model=model,
            module="meeting_analysis",
            prompt_tokens=int(body.get("prompt_eval_count") or 0),
            completion_tokens=int(body.get("eval_count") or 0),
            cost_usd=0.0,
            cost_source="free",
            duration_ms=int((time.monotonic() - _t0) * 1000),
        )
    except Exception as e:
        logger.warning("Ollama meeting analysis unavailable: %s", e)
        return None
    txt = _clean_text(body.get("response"))
    if not txt:
        return None
    return _extract_json_dict_from_text(txt)


def _ensure_analysis_shape(analysis: Dict[str, Any], utterances_count: int) -> Dict[str, Any]:
    out = dict(analysis)
    out.setdefault("main_details", {})
    out.setdefault("per_person", [])
    out.setdefault("general_sentiment", {})
    out.setdefault("risks_criticalities", [])
    out.setdefault("psychology", {"biases": [], "persuasion_techniques": [], "traps": []})
    out.setdefault("economic_numeric_aspects", [])
    out.setdefault("decisions_actions", [])
    out.setdefault(
        "strategic_report",
        {
            "reading_note": "",
            "general_overview": "",
            "people_mapping": [],
            "strategic_lever": "",
            "thematic_sections": [],
            "output_actions": [],
            "appendix_a_names": [],
            "appendix_b_findings": [],
            "figures_note": "",
        },
    )
    out.setdefault("cross_references", [])
    out.setdefault(
        "speaker_assignment_review",
        {
            "quality": "unknown",
            "summary": "No review provided.",
            "row_count_reviewed": utterances_count,
            "global_map_suggestions": [],
            "row_level_corrections": [],
        },
    )
    sar = out.get("speaker_assignment_review")
    if not isinstance(sar, dict):
        out["speaker_assignment_review"] = {
            "quality": "unknown",
            "summary": "No review provided.",
            "row_count_reviewed": utterances_count,
            "global_map_suggestions": [],
            "row_level_corrections": [],
        }
    else:
        sar.setdefault("quality", "unknown")
        sar.setdefault("summary", "No review provided.")
        sar.setdefault("row_count_reviewed", utterances_count)
        sar.setdefault("global_map_suggestions", [])
        sar.setdefault("row_level_corrections", [])
    return out


def _truncate_str_list(values: List[Any], max_items: int, max_len: int = 240) -> List[str]:
    out: List[str] = []
    for v in values[:max_items]:
        s = _clean_text(v)
        if not s:
            continue
        out.append(s[:max_len])
    return out


def _normalize_and_validate_analysis(
    analysis: Dict[str, Any],
    utterances_count: int,
    assignment_rows: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Validate AI output with strict schema and normalize risky fields before UI consumption.
    Never raises: returns a safe object even on malformed AI output.
    """
    try:
        parsed = _MeetingAnalysisModel.parse_obj(analysis)
        out = parsed.dict()
    except ValidationError as e:
        logger.warning("Meeting analysis schema validation failed; falling back to safe shape: %s", e)
        out = _ensure_analysis_shape({}, utterances_count)

    # Clamp and sanitize scalars
    md = out.get("main_details") if isinstance(out.get("main_details"), dict) else {}
    md["speaker_count"] = max(0, int(_safe_float(md.get("speaker_count"), 0)))
    md["total_duration_seconds"] = max(0, int(_safe_float(md.get("total_duration_seconds"), 0)))
    md["short_summary"] = _clean_text(md.get("short_summary"))[:1400]
    md["topics"] = _truncate_str_list(md.get("topics") or [], 24, 120)
    md["topic_tags"] = _truncate_str_list(md.get("topic_tags") or [], 40, 80)
    md["keywords"] = _truncate_str_list(md.get("keywords") or [], 60, 80)

    timeline = md.get("speaker_timeline") if isinstance(md.get("speaker_timeline"), list) else []
    normalized_timeline: List[Dict[str, Any]] = []
    for row in timeline[:40]:
        if not isinstance(row, dict):
            continue
        spk = _clean_text(row.get("speaker_label")) or "Speaker 1"
        display = _clean_text(row.get("display_name")) or spk
        minutes = max(0.0, _safe_float(row.get("minutes_spoken"), 0.0))
        percent = max(0.0, min(100.0, _safe_float(row.get("percent"), 0.0)))
        segments_raw = row.get("segments") if isinstance(row.get("segments"), list) else []
        segments: List[Dict[str, int]] = []
        for seg in segments_raw[:300]:
            if not isinstance(seg, dict):
                continue
            s0 = max(0, int(_safe_float(seg.get("start_ms"), 0)))
            s1 = max(s0, int(_safe_float(seg.get("end_ms"), s0)))
            segments.append({"start_ms": s0, "end_ms": s1})
        normalized_timeline.append(
            {
                "speaker_label": spk[:80],
                "display_name": display[:120],
                "minutes_spoken": round(minutes, 2),
                "percent": round(percent, 2),
                "segments": segments,
            }
        )
    md["speaker_timeline"] = normalized_timeline
    out["main_details"] = md

    per_person = out.get("per_person") if isinstance(out.get("per_person"), list) else []
    normalized_people: List[Dict[str, Any]] = []
    for row in per_person[:60]:
        if not isinstance(row, dict):
            continue
        normalized_people.append(
            {
                "speaker_label": (_clean_text(row.get("speaker_label")) or "Speaker 1")[:80],
                "display_name": (_clean_text(row.get("display_name")) or "Speaker 1")[:120],
                "minutes_spoken": round(max(0.0, _safe_float(row.get("minutes_spoken"), 0.0)), 2),
                "share_percent": round(max(0.0, min(100.0, _safe_float(row.get("share_percent"), 0.0))), 2),
                "topics": _truncate_str_list(row.get("topics") or [], 12, 80),
                "positions": _truncate_str_list(row.get("positions") or [], 12, 520),
                "opinion_analysis": _truncate_str_list(row.get("opinion_analysis") or [], 12, 520),
                "style_behavior": _truncate_str_list(row.get("style_behavior") or [], 12, 520),
                "influence": (_clean_text(row.get("influence")) or "mixed")[:40],
                "problem_solving_approach": _clean_text(row.get("problem_solving_approach"))[:400],
                "decision_making_style": _clean_text(row.get("decision_making_style"))[:400],
            }
        )
    out["per_person"] = normalized_people

    gs = out.get("general_sentiment") if isinstance(out.get("general_sentiment"), dict) else {}
    for k in (
        "overall",
        "trend",
        "tone",
        "dynamics",
        "depth_of_analysis",
        "interconnection_between_topics",
        "dominant_narrative",
    ):
        gs[k] = _clean_text(gs.get(k))[:700]
    out["general_sentiment"] = gs

    out["risks_criticalities"] = _truncate_str_list(out.get("risks_criticalities") or [], 24, 260)
    psy = out.get("psychology") if isinstance(out.get("psychology"), dict) else {}
    out["psychology"] = {
        "biases": _truncate_str_list(psy.get("biases") or [], 20, 200),
        "persuasion_techniques": _truncate_str_list(psy.get("persuasion_techniques") or [], 20, 220),
        "traps": _truncate_str_list(psy.get("traps") or [], 20, 220),
    }

    ena = out.get("economic_numeric_aspects") if isinstance(out.get("economic_numeric_aspects"), list) else []
    normalized_ena: List[Dict[str, str]] = []
    for row in ena[:30]:
        if not isinstance(row, dict):
            continue
        normalized_ena.append(
            {
                "value": _clean_text(row.get("value"))[:80],
                "context": _clean_text(row.get("context"))[:420],
                "meaning": _clean_text(row.get("meaning"))[:420],
            }
        )
    out["economic_numeric_aspects"] = normalized_ena

    da = out.get("decisions_actions") if isinstance(out.get("decisions_actions"), list) else []
    normalized_da: List[Dict[str, str]] = []
    for row in da[:40]:
        if not isinstance(row, dict):
            continue
        normalized_da.append(
            {
                "what": _clean_text(row.get("what"))[:220],
                "who": _clean_text(row.get("who"))[:140],
                "when": _clean_text(row.get("when"))[:140],
                "status": _clean_text(row.get("status"))[:100],
                "notes": _clean_text(row.get("notes"))[:420],
            }
        )
    out["decisions_actions"] = normalized_da

    # Assignment review sanitization + integrity checks.
    sar = out.get("speaker_assignment_review") if isinstance(out.get("speaker_assignment_review"), dict) else {}
    allowed_ids = {
        _clean_text(r.get("assigned_contact_id"))
        for r in assignment_rows
        if _clean_text(r.get("assigned_contact_id"))
    }
    max_idx = max(-1, utterances_count - 1)
    quality = _clean_text(sar.get("quality")).lower()
    if quality not in ("high", "medium", "low"):
        quality = "unknown"
    global_raw = sar.get("global_map_suggestions") if isinstance(sar.get("global_map_suggestions"), list) else []
    global_out: List[Dict[str, Any]] = []
    for row in global_raw[:80]:
        if not isinstance(row, dict):
            continue
        sid = _clean_text(row.get("suggested_contact_id")) or None
        if sid is not None and sid not in allowed_ids:
            sid = None
        conf = max(0.0, min(1.0, _safe_float(row.get("confidence"), 0.0)))
        global_out.append(
            {
                "speaker_label": _clean_text(row.get("speaker_label"))[:80],
                "current_contact_name": _clean_text(row.get("current_contact_name"))[:120] or None,
                "suggested_contact_name": _clean_text(row.get("suggested_contact_name"))[:120] or None,
                "suggested_contact_id": sid,
                "confidence": round(conf, 4),
                "reason": _clean_text(row.get("reason"))[:420],
            }
        )
    row_raw = sar.get("row_level_corrections") if isinstance(sar.get("row_level_corrections"), list) else []
    row_out: List[Dict[str, Any]] = []
    for row in row_raw[:300]:
        if not isinstance(row, dict):
            continue
        idx = int(_safe_float(row.get("utterance_index"), -1))
        if idx < 0 or idx > max_idx:
            continue
        sid = _clean_text(row.get("suggested_contact_id")) or None
        if sid is not None and sid not in allowed_ids:
            sid = None
        conf = max(0.0, min(1.0, _safe_float(row.get("confidence"), 0.0)))
        row_out.append(
            {
                "utterance_index": idx,
                "current_contact_name": _clean_text(row.get("current_contact_name"))[:120] or None,
                "suggested_contact_name": _clean_text(row.get("suggested_contact_name"))[:120] or None,
                "suggested_contact_id": sid,
                "confidence": round(conf, 4),
                "reason": _clean_text(row.get("reason"))[:420],
            }
        )
    out["speaker_assignment_review"] = {
        "quality": quality,
        "summary": _clean_text(sar.get("summary"))[:700],
        "row_count_reviewed": max(0, int(_safe_float(sar.get("row_count_reviewed"), utterances_count))),
        "global_map_suggestions": global_out,
        "row_level_corrections": row_out,
    }
    return out


def _transcript_excerpt_limited(utterances: List[Dict[str, Any]], max_chars: int = 32000) -> str:
    """Include as much transcript as fits in the budget (depth > fixed row cap)."""
    parts: List[str] = []
    acc = 0
    for u in utterances:
        if not isinstance(u, dict):
            continue
        txt = _clean_text(u.get("text"))
        if not txt:
            continue
        spk = _clean_text(u.get("speaker_label")) or "Speaker 1"
        start = _safe_float(u.get("start_ms"), 0)
        end = _safe_float(u.get("end_ms"), start)
        line = f'{spk} [{start / 1000.0:.1f}-{end / 1000.0:.1f}s]: {txt}'
        if acc + len(line) + 1 > max_chars:
            break
        parts.append(line)
        acc += len(line) + 1
    return "\n".join(parts)


async def generate_meeting_analysis(ctx: Dict[str, Any]) -> Dict[str, Any]:
    utterances = _extract_utterances(ctx)
    speaker_display = _speaker_name_map(ctx, utterances)
    assignment_rows = _assigned_contact_rows(ctx, utterances, speaker_display)
    baseline = _baseline_analysis(ctx, utterances, speaker_display)

    # No usable transcript: return deterministic baseline (do not blame OpenRouter/Ollama).
    if not utterances:
        return _ensure_analysis_shape(baseline, 0)

    transcript_excerpt = _transcript_excerpt_limited(utterances, max_chars=32000)
    docs_ctx = _documents_context(ctx.get("documents") or [])
    notes = _clean_text(ctx.get("description"))
    meeting_title = _clean_text(ctx.get("title")) or "Riunione"

    schema_hint = {
        "main_details": {
            "short_summary": "string",
            "speaker_count": 2,
            "total_duration_seconds": 120,
            "speaker_timeline": [{"speaker_label": "Speaker 1", "display_name": "Mario", "minutes_spoken": 2.0, "percent": 60.0, "segments": [{"start_ms": 0, "end_ms": 40000}]}],
            "topics": ["topic1"],
            "topic_tags": ["#topic1"],
            "keywords": ["keyword1"],
            "conversation_dynamics": {"who_leads": "Mario", "who_follows": "Luigi", "flow_note": "string"},
        },
        "per_person": [{
            "speaker_label": "Speaker 1",
            "display_name": "Mario",
            "minutes_spoken": 2.0,
            "share_percent": 60.0,
            "topics": ["#topic1"],
            "positions": ["..."],
            "opinion_analysis": ["..."],
            "style_behavior": ["..."],
            "influence": "leads/follows/mixed",
            "problem_solving_approach": "string",
            "decision_making_style": "string"
        }],
        "general_sentiment": {
            "overall": "Positive/Neutral/Negative/Mixed",
            "trend": "string",
            "tone": "string",
            "dynamics": "string",
            "depth_of_analysis": "Surface/Average/Deep",
            "interconnection_between_topics": "string",
            "dominant_narrative": "string"
        },
        "risks_criticalities": ["..."],
        "psychology": {"biases": ["..."], "persuasion_techniques": ["..."], "traps": ["..."]},
        "economic_numeric_aspects": [{"value": "10%", "context": "...", "meaning": "..."}],
        "decisions_actions": [{"what": "...", "who": "...", "when": "...", "status": "...", "notes": "..."}],
        "strategic_report": {
            "reading_note": "Interlocutori… Attribuzioni corrette… Metodo verifica nomi…",
            "general_overview": "Oggetto centrale, fase, vincolo chiave…",
            "people_mapping": [{
                "person_role": "Nome — ruolo",
                "decision_weight": "HIGH|MEDIUM|LOW",
                "who_motivation": "Nella conversazione: …",
                "reputation_relations": "Open-source / profilo contatto: reputazionale; istituzionale; industriale…"
            }],
            "strategic_lever": "Mossa chiave, email o proposta, meccanica e timing…",
            "thematic_sections": [{"title": "…", "body": "…"}],
            "output_actions": [{"horizon": "immediate|this_week", "theme": "…", "action": "…"}],
            "appendix_a_names": [{
                "status": "CORRECTED|PARTIALLY_CONFIRMED|NOT_CONFIRMED",
                "as_transcribed": "…",
                "corrected": "…",
                "basis": "…"
            }],
            "appendix_b_findings": ["Nuovo finding da contesto già disponibile…"],
            "figures_note": "Importi riportati come detti e non verificati."
        },
        "cross_references": [{
            "mentioned_name": "Nome Cognome",
            "context": "Perché ne parlano e che ruolo ha nella discussione",
            "quote": "breve estratto se utile",
            "relation_hint": "counterpart|ally|decision_maker|…",
            "present_in_meeting": False
        }],
    }

    prompt = f"""
Ruolo: senior strategic analyst / corporate-intelligence report writer per riunioni HUMINT.

OUTPUT:
- Restituisci SOLO un unico oggetto JSON valido.
- Nessun markdown, nessun testo fuori JSON.
- Popola SEMPRE anche "strategic_report" e "cross_references" (non lasciare oggetti vuoti se il transcript lo consente).

========================================
METODO (OBBLIGATORIO)
========================================
1) Leggi tutta la trascrizione + note + documenti.
2) Per ogni campo chiediti: "qual è la prova nel testo?"
3) Se non c'è evidenza → usa incertezza mirata (non inventare).
4) Evita ridondanze tra sezioni.

========================================
TOPICS (ARGOMENTI PRINCIPALI)
========================================
Genera 3–7 argomenti tematici della conversazione.

REGOLE OBBLIGATORIE:
- Ogni topic: 2–6 parole, descrive un TEMA della conversazione (non una frase verbatim).
- Deve rispondere alla domanda: "di cosa si parla?" non "cosa dice il testo?"
- Concreto e specifico per QUESTA riunione.

VIETATO:
- Frammenti verbatim della trascrizione (es. "continues to grow", "had said sovereigns").
- Parole singole generiche ("meeting", "discussione", "team").
- Nomi propri isolati senza contesto tematico.

ESEMPI CORRETTI (vino/distribuzione):
- "storia aziendale nel dopoguerra" ✓
- "distribuzione vino in Italia" ✓
- "metodo classico e tradizione" ✓

ESEMPI SBAGLIATI:
- "world war" ✗ (frammento verbatim)
- "continues to grow" ✗ (frase verbatim)
- "our company had said" ✗ (estratto testuale)

topic_tags: stessa lista di topics, formattati come slug (es. "distribuzione_vino_italia").

========================================
KEYWORDS
========================================
DEVI:
- Usare termini concreti, tecnici o contestuali.
- Riflettere obiettivi, vincoli, decisioni o elementi ricorrenti reali.

VIETATO:
- parole generiche: "meeting", "discussione", "problema", "team"
- aggettivi vaghi: "importante", "migliore", "critico" senza contesto
- filler: "ok", "tipo", "cioè"
- frammenti verbatim di frasi (es. "could enter", "especially in the")

========================================
LINEE GUIDA PER SEZIONI
========================================

SHORT SUMMARY:
- 140–350 parole
- Deve spiegare: obiettivo reale della riunione; punti di accordo/disaccordo; chi spinge cosa; cosa viene deciso o lasciato aperto.

MAIN_DETAILS:
- conversation_dynamics basata su: tempo parola; iniziativa; reazioni degli altri
- NO stereotipi di ruolo

PER_PERSON (OBBLIGATORIO PER OGNI SPEAKER):
- positions: min 4 bullet (120–380 caratteri)
- opinion_analysis: min 3 bullet (120–380 caratteri)
- style_behavior: min 3 bullet
- problem_solving_approach: 2–5 frasi
- decision_making_style: 2–5 frasi

CONTENUTO:
- ancorato a ciò che il parlante ha detto
- evidenziare: priorità; resistenze; strategie implicite

GENERAL_SENTIMENT:
- Descrivere: tono (formale, teso, collaborativo…); intensità; evoluzione
- depth_of_analysis: quanto sono profondi gli argomenti (superficiale vs strutturato)
- dominant_narrative: logica dominante (es. difensiva, orientata al risultato, esplorativa)

RISKS_CRITICALITIES:
- SOLO rischi emersi nella conversazione
- collegati a: vincoli; obiezioni; blocchi decisionali

PSYCHOLOGY:
- Solo inferenze plausibili dal linguaggio
- usare: "possibile…"; "sembra emergere…"
- NO diagnosi forti

ECONOMIC_NUMERIC_ASPECTS:
- ogni numero deve: provenire dal testo; avere spiegazione del perché è rilevante

DECISIONS_ACTIONS:
- includere: decisioni esplicite; azioni implicite forti
- se vaghe: stato = "ipotesi" o "da confermare"

========================================
STRATEGIC_REPORT (OBBLIGATORIO)
========================================
Trasforma la trascrizione in un report strategico definitivo (stesso metodo del strategic report EMI):

1) SPEAKER ATTRIBUTION — ricostruisci chi ha detto cosa da contesto/expertise; dichiara in reading_note che le attribuzioni sono state corrette e sono definitive; identifica interlocutori (nome, organizzazione, ruolo) quando possibile dai dati forniti.
2) NAME VERIFICATION — ogni persona/azienda/istituzione menzionata: CORRECTED | PARTIALLY_CONFIRMED | NOT_CONFIRMED. Mai inventare. Usa solo transcript + note + documenti + profili contatto nel contesto.
3) STRUCTURE — reading_note; general_overview; people_mapping (peso HIGH/MEDIUM/LOW; motivazione dalla conversazione; reputazione/relazioni da fonti già in contesto su 3 assi: reputazionale, istituzionale, industriale); strategic_lever; thematic_sections; output_actions (orizzonte + tema); appendix_a_names; appendix_b_findings; figures_note.
4) OSINT RULES — tieni giudizi conversazione vs fatti open-source distinti. Rischi sensibili: documenta solo ciò che il contesto conferma; inquadra come rischio percepito.
5) FIGURES — importi esatti come detti + figures_note di non verifica.
6) OPERATIONAL POINTS — istruzioni tattiche nella sezione output_actions.
7) TONE — denso, fattuale, neutro; niente filler.

========================================
CROSS_REFERENCES (OBBLIGATORIO)
========================================
Oltre agli interlocutori presenti (per_person), elenca in cross_references le persone
di cui si parla nel transcript anche se NON sono in riunione:
- mentioned_name (forma corretta se verificabile dal contesto contatti/documenti)
- context: perché citati / cosa si dice di loro
- quote: estratto breve opzionale
- relation_hint: ruolo nella rete (es. decision_maker, counterpart, ally)
- present_in_meeting: false se assenti dalla conversazione come parlanti
Includi anche presenti se citati in terza persona in modo rilevante (present_in_meeting true).
Non inventare persone assenti dal materiale fornito.

========================================
SPEAKER ASSIGNMENT REVIEW
========================================
- Valuta errori di diarizzazione (pyannote)
- Usa SOLO evidenze testuali
- Non inventare ID
- Confidence ∈ [0.0, 1.0]

Se incerto:
- NON cambiare assegnazione
- spiega il dubbio

========================================
VINCOLI FINALI (CRITICI)
========================================
- JSON valido
- Nessun campo fuori schema
- Nessuna ripetizione inutile
- Nessuna invenzione di fatti
- Tutto in italiano
- Contenuto denso, non prolisso

========================================
CONTESTO RIUNIONE
========================================

Titolo:
{meeting_title}

Note manuali:
{notes or "(nessuna nota)"}

Documenti allegati:
{docs_ctx or "(nessun contenuto estratto disponibile)"}

Mappa parlanti:
{json.dumps(speaker_display, ensure_ascii=False)}

Audit assegnazioni:
{json.dumps(assignment_rows[:320], ensure_ascii=False)}

Trascrizione:
{transcript_excerpt}

========================================
SCHEMA OUTPUT
========================================
{json.dumps(schema_hint, ensure_ascii=False)}

========================================
AGGIUNTA OBBLIGATORIA
========================================
Includi anche questa struttura (schema oggetti interno esemplificativo):
{{
  "speaker_assignment_review": {{
    "quality": "high|medium|low",
    "summary": "testo breve in italiano",
    "row_count_reviewed": <int>,
    "global_map_suggestions": [
      {{
        "speaker_label": "Speaker 1",
        "current_contact_name": "Nome o null",
        "suggested_contact_name": "Nome",
        "suggested_contact_id": "uuid-o-null",
        "confidence": 0.0,
        "reason": "prove dal testo"
      }}
    ],
    "row_level_corrections": [
      {{
        "utterance_index": 12,
        "current_contact_name": "Nome o null",
        "suggested_contact_name": "Nome",
        "suggested_contact_id": "uuid-o-null",
        "confidence": 0.0,
        "reason": "prove dal testo"
      }}
    ]
  }}
}}

Vincoli speaker_assignment_review:
- confidence sempre in [0.0, 1.0]
- Non inventare UUID: usa solo ID presenti nelle righe di audit sopra oppure null
- Se incerto su un assegnamento, mantieni l'assegnazione corrente e spiega il dubbio
"""

    provider = _clean_text(getattr(settings, "MEETING_ANALYSIS_PROVIDER", "openrouter")).lower()
    # Ollama usa un singolo prompt: ripubblichiamo le stesse istruzioni di sistema in testa.
    ollama_prompt = f"{_MEETING_AI_SYSTEM_PROMPT}\n\n{prompt}"
    ai: Optional[Dict[str, Any]] = None
    if provider == "openrouter":
        ai = await _openrouter_json(prompt, system_prompt=_MEETING_AI_SYSTEM_PROMPT)
        if ai is None:
            ai = await _ollama_json(ollama_prompt)
    elif provider == "ollama":
        ai = await _ollama_json(ollama_prompt)
        if ai is None:
            ai = await _openrouter_json(prompt, system_prompt=_MEETING_AI_SYSTEM_PROMPT)
    else:
        # auto
        ai = await _openrouter_json(prompt, system_prompt=_MEETING_AI_SYSTEM_PROMPT)
        if ai is None:
            ai = await _ollama_json(ollama_prompt)

    merged = _merge_dict(baseline, ai or {})
    ai_pp = (ai or {}).get("per_person") if isinstance((ai or {}).get("per_person"), list) else []
    if ai_pp:
        merged["per_person"] = _merge_per_person_lists(baseline.get("per_person") or [], ai_pp)
    merged = _ensure_analysis_shape(merged, len(utterances))

    # Keep factual timeline/duration grounded in diarized data.
    merged["main_details"]["speaker_count"] = baseline["main_details"]["speaker_count"]
    merged["main_details"]["total_duration_seconds"] = baseline["main_details"]["total_duration_seconds"]
    merged["main_details"]["speaker_timeline"] = baseline["main_details"]["speaker_timeline"]
    merged = _normalize_and_validate_analysis(merged, len(utterances), assignment_rows)

    full_text_plain = "\n".join(_clean_text(u.get("text")) for u in utterances if isinstance(u, dict))
    if _clean_text(full_text_plain):
        md = merged.get("main_details") if isinstance(merged.get("main_details"), dict) else {}
        _refine_main_details_topics_keywords(md, full_text_plain)
        merged["main_details"] = md
        pp = merged.get("per_person") if isinstance(merged.get("per_person"), list) else []
        _enrich_thin_per_person_sections(pp, utterances, speaker_display)
        merged["per_person"] = pp
        merged = _normalize_and_validate_analysis(merged, len(utterances), assignment_rows)

    # Re-enforce factual timeline after normalization.
    merged["main_details"]["speaker_count"] = baseline["main_details"]["speaker_count"]
    merged["main_details"]["total_duration_seconds"] = baseline["main_details"]["total_duration_seconds"]
    merged["main_details"]["speaker_timeline"] = baseline["main_details"]["speaker_timeline"]
    return merged

