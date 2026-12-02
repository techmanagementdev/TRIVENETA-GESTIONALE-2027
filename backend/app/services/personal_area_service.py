"""
Area Personale — event-driven self twin cached in users.settings.personal_area.

Mirrors contact_intel_service: cheap aggregation after meeting analyze / Plaud,
optional LLM for meeting insight + path recalculation.
GET /personal-area auto-rebuilds when meetings or personal_links are newer than
the cached snapshot (cooldown skips no-op navigations).
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

import httpx
from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models.user import User
from app.services.ai_usage import openrouter_usage_payload, record_openrouter_usage

_log = logging.getLogger(__name__)

PERSONAL_AREA_VERSION = 1
PATH_RECALC_COOLDOWN = timedelta(hours=24)
LAZY_ENRICH_COOLDOWN = timedelta(hours=6)
DEFAULT_GOAL_TITLE = "Comunicazione più chiara e persuasiva in riunione"
_EMPTY_SITUAZIONE_MARKERS = (
    "Collega la tua voce",
    "Ancora nessuna evidenza",
    "Nessuna riunione con speaker",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(raw: Any) -> Optional[datetime]:
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except Exception:
        return None


# Match reasons from resolve_self_per_person — never expose snake_case to users.
_MATCH_REASON_IT: Dict[str, str] = {
    "solo_single_speaker": "riunione a voce unica",
    "solo_dominant_speaker": "nota personale con uno speaker principale",
    "solo_synthetic": "nota personale senza diarizzazione",
    "full_name": "riconosciuto dal tuo nome",
    "self_contact_map": "voce già collegata al twin",
}


def humanize_match_reason(reason: Optional[str]) -> str:
    """Italian label for speaker-match reason codes (API / UI safe)."""
    key = _clean(reason)
    if not key:
        return ""
    return _MATCH_REASON_IT.get(key, key.replace("_", " "))


def _clean(v: Any) -> str:
    return str(v or "").strip()


def _norm_name(s: str) -> str:
    s = _clean(s).lower()
    s = re.sub(r"\s+", " ", s)
    return s


def empty_personal_area() -> Dict[str, Any]:
    goal_id = str(uuid.uuid4())
    steps = [
        {
            "id": "1",
            "title": "Ascolto attivo",
            "description": "Riduci interruzioni e fai almeno 2 domande aperte per riunione.",
            "status": "current",
            "activities": ["Prepara 2 domande prima della riunione", "Annota cosa emerge dall'interlocutore"],
        },
        {
            "id": "2",
            "title": "Chiarezza del messaggio",
            "description": "Struttura interventi in 1 tesi + 2 punti di supporto.",
            "status": "pending",
            "activities": ["Usa la struttura tesi → prova → richiesta"],
        },
        {
            "id": "3",
            "title": "Gestione obiezioni",
            "description": "Rispondi alle obiezioni senza difenderti; riformula e proponi.",
            "status": "pending",
            "activities": ["Pratica: 'Capisco il punto…' + alternativa"],
        },
        {
            "id": "4",
            "title": "Follow-through",
            "description": "Chiudi ogni riunione con 1 impegno concreto e scadenza.",
            "status": "pending",
            "activities": ["Scrivi next action entro 24h"],
        },
        {
            "id": "5",
            "title": "Influenza costruttiva",
            "description": "Guida la decisione senza monopolizzare il tempo di parola.",
            "status": "pending",
            "activities": ["Bilancia la quota di parola ~30–45%"],
        },
    ]
    return {
        "version": PERSONAL_AREA_VERSION,
        "self_contact_id": None,
        "self_speaker_labels": {},
        "snapshot": {
            "updated_at": None,
            "meetings_count": 0,
            "strengths": [],
            "gaps": [],
            "situazione": "Collega la tua voce nelle riunioni per iniziare il twin personale.",
            "talk_ratio_avg": None,
            "evidence_meeting_ids": [],
        },
        "goals": [
            {
                "id": goal_id,
                "title": DEFAULT_GOAL_TITLE,
                "description": "Migliorare efficacia comunicativa, negoziazione e follow-through.",
                "progress": 0,
                "current_step": 1,
                "steps": steps,
            }
        ],
        "path": {
            "version": 0,
            "computed_at": None,
            "ai_insight": "Completa almeno una riunione con la tua voce collegata per generare insight.",
            "situazione": "Ancora nessuna evidenza da riunioni.",
        },
        "next_steps": [
            {
                "text": "Collega la tua voce (Sono io) in Area Personale o sulla mappa speaker di una riunione.",
                "due_week": "questa settimana",
                "meeting_id": None,
            }
        ],
        "last_meeting_insight": None,
        "path_recalc_at": None,
        "lazy_enrich_attempted_at": None,
        "personal_links": [],
        "setup_needed": True,
    }


def normalize_personal_links(raw: Any) -> List[str]:
    """Deduplicate and keep http(s) URLs only (max 12)."""
    items: List[str] = []
    if isinstance(raw, str):
        raw = re.split(r"[\s,;]+", raw)
    if not isinstance(raw, list):
        return []
    seen = set()
    for item in raw:
        url = _clean(item)
        if not url:
            continue
        if not re.match(r"^https?://", url, re.IGNORECASE):
            if re.match(r"^[\w.-]+\.[a-z]{2,}(/|$)", url, re.IGNORECASE):
                url = "https://" + url
            else:
                continue
        key = url.rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        items.append(url.rstrip("/"))
        if len(items) >= 12:
            break
    return items


def normalize_personal_area(raw: Any) -> Dict[str, Any]:
    base = empty_personal_area()
    if not isinstance(raw, dict):
        return base
    out = {
        **base,
        **{k: v for k, v in raw.items() if k in base or k in ("version", "lazy_enrich_attempted_at")},
    }
    out["version"] = PERSONAL_AREA_VERSION
    if out.get("self_contact_id"):
        out["self_contact_id"] = str(out["self_contact_id"])
    else:
        out["self_contact_id"] = None
    if not isinstance(out.get("self_speaker_labels"), dict):
        out["self_speaker_labels"] = {}
    if not isinstance(out.get("snapshot"), dict):
        out["snapshot"] = base["snapshot"]
    else:
        out["snapshot"] = {**base["snapshot"], **out["snapshot"]}
    if not isinstance(out.get("goals"), list) or not out["goals"]:
        out["goals"] = base["goals"]
    if not isinstance(out.get("path"), dict):
        out["path"] = base["path"]
    else:
        out["path"] = {**base["path"], **out["path"]}
    if not isinstance(out.get("next_steps"), list):
        out["next_steps"] = base["next_steps"]
    out["personal_links"] = normalize_personal_links(out.get("personal_links"))
    # Keep setup prompt until the user links their voice — sparse solo_synthetic
    # evidence must not hide «Collega la tua voce».
    out["setup_needed"] = not bool(out.get("self_contact_id")) and not out["self_speaker_labels"]
    return out


def get_personal_area_from_settings(user_settings: Any) -> Dict[str, Any]:
    settings_dict = user_settings if isinstance(user_settings, dict) else {}
    return normalize_personal_area(settings_dict.get("personal_area"))


def is_personal_area_unenriched(area: Any) -> bool:
    """True when cache is missing, placeholder, or only sparse solo_synthetic evidence."""
    normalized = normalize_personal_area(area if isinstance(area, dict) else {})
    snap = normalized.get("snapshot") or {}
    count = int(snap.get("meetings_count") or 0)
    if count <= 0 or not snap.get("updated_at"):
        return True
    sit = _clean(snap.get("situazione"))
    if any(marker in sit for marker in _EMPTY_SITUAZIONE_MARKERS):
        return True
    strengths = snap.get("strengths") or []
    gaps = snap.get("gaps") or []
    if strengths or gaps:
        return False
    # Empty strengths/gaps + synthetic / empty-memo enrichment → treat as unenriched
    if "solo_synthetic" in sit:
        return True
    insight = (
        normalized.get("last_meeting_insight")
        if isinstance(normalized.get("last_meeting_insight"), dict)
        else {}
    )
    delta = _clean(insight.get("delta")).lower()
    if insight.get("source") == "deterministic" and (
        "insufficiente" in delta or not delta
    ):
        return True
    if count <= 1 and not strengths and not gaps:
        return True
    return False


def _personal_links_fingerprint(links: Any) -> str:
    return "\n".join(normalize_personal_links(links))


def personal_links_out_of_sync(area: Any) -> bool:
    """True when saved personal_links differ from what last went into Situazione attuale."""
    normalized = normalize_personal_area(area if isinstance(area, dict) else {})
    links = normalize_personal_links(normalized.get("personal_links"))
    snap = normalized.get("snapshot") or {}
    applied = snap.get("personal_links_fingerprint")
    if applied is None:
        # Legacy snapshots: one catch-up rebuild when links exist
        return bool(links)
    return applied != _personal_links_fingerprint(links)


def should_attempt_lazy_enrich(area: Any) -> bool:
    """Sync guard for empty/sparse cache (cooldown). Prefer should_refresh_personal_area for GET."""
    if not is_personal_area_unenriched(area):
        return False
    normalized = normalize_personal_area(area if isinstance(area, dict) else {})
    last = _parse_iso(normalized.get("lazy_enrich_attempted_at"))
    if last and datetime.now(timezone.utc) - last < LAZY_ENRICH_COOLDOWN:
        return False
    return True


async def _has_enrichable_activity_after(
    db: AsyncSession,
    user_id: UUID,
    since: Optional[datetime],
) -> bool:
    """True if user has enrichable meetings (or analyses) newer than `since` (or any if since is None)."""
    params: Dict[str, Any] = {"uid": str(user_id)}
    time_clause = ""
    if since is not None:
        params["since"] = since
        time_clause = (
            " AND ("
            "  m.updated_at > :since"
            "  OR m.created_at > :since"
            "  OR EXISTS ("
            "    SELECT 1 FROM meeting_analysis ma2"
            "    WHERE ma2.meeting_id = m.id AND ma2.created_at > :since"
            "  )"
            ")"
        )
    result = await db.execute(
        sa_text(
            "SELECT EXISTS ("
            "  SELECT 1 FROM meetings m "
            "  WHERE m.created_by = :uid AND ("
            "    EXISTS (SELECT 1 FROM meeting_analysis ma WHERE ma.meeting_id = m.id)"
            "    OR length(trim(coalesce(m.transcription, ''))) > 40"
            "    OR (m.transcription_diarized->'plaud'->>'solo_or_self_only') = 'true'"
            "  )"
            f"{time_clause}"
            "  LIMIT 1"
            ")"
        ),
        params,
    )
    return bool(result.scalar())


async def should_refresh_personal_area(
    db: AsyncSession,
    user_id: UUID,
    area: Any,
) -> bool:
    """
    Decide whether GET /personal-area should rebuild the twin.

    Refresh when:
    - personal_links changed since last Situazione apply
    - enrichable meetings/analyses are newer than snapshot.updated_at
    - cache is empty/sparse (with cooldown if nothing new since last attempt)
    """
    normalized = normalize_personal_area(area if isinstance(area, dict) else {})
    if personal_links_out_of_sync(normalized):
        return True

    snap = normalized.get("snapshot") or {}
    snap_at = _parse_iso(snap.get("updated_at"))
    if await _has_enrichable_activity_after(db, user_id, snap_at):
        return True

    if not is_personal_area_unenriched(normalized):
        return False

    last = _parse_iso(normalized.get("lazy_enrich_attempted_at"))
    if last and datetime.now(timezone.utc) - last < LAZY_ENRICH_COOLDOWN:
        return False
    return True


async def _user_has_enrichable_meetings(db: AsyncSession, user_id: UUID) -> bool:
    """Meetings with analysis or usable transcript (Plaud/native) that can feed the twin."""
    return await _has_enrichable_activity_after(db, user_id, None)


async def ensure_personal_area_from_meetings(db: AsyncSession, user: User) -> Dict[str, Any]:
    """
    Auto twin refresh on Area Personale load: rebuild when meetings/links are newer
    than the cached snapshot, or when the cache is empty/sparse. Cooldown skips
    repeated LLM work when nothing changed.
    """
    area = await ensure_self_contact(db, user)
    user = await db.get(User, user.id) or user
    area = get_personal_area_from_settings(user.settings)
    if not await should_refresh_personal_area(db, user.id, area):
        return area
    if not await _user_has_enrichable_meetings(db, user.id) and not personal_links_out_of_sync(area):
        area["lazy_enrich_attempted_at"] = _now_iso()
        return await persist_personal_area(db, user, area)
    try:
        rebuilt = await rebuild_snapshot_from_meetings(db, user)
        rebuilt["lazy_enrich_attempted_at"] = _now_iso()
        return await persist_personal_area(db, user, rebuilt)
    except Exception as exc:
        _log.warning("ensure_personal_area_from_meetings failed user=%s: %s", user.id, exc, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
        area = get_personal_area_from_settings(user.settings)
        area["lazy_enrich_attempted_at"] = _now_iso()
        try:
            return await persist_personal_area(db, user, area)
        except Exception:
            return area


async def persist_personal_area(db: AsyncSession, user: User, area: Dict[str, Any]) -> Dict[str, Any]:
    normalized = normalize_personal_area(area)
    existing = user.settings if isinstance(user.settings, dict) else {}
    user.settings = {**existing, "personal_area": normalized}
    flag_modified(user, "settings")
    await db.commit()
    await db.refresh(user)
    return normalized


def resolve_self_per_person(
    *,
    analysis: Dict[str, Any],
    speaker_contact_map: Optional[Dict[str, Any]],
    personal_area: Dict[str, Any],
    user_full_name: Optional[str],
    meeting_id: Optional[str] = None,
    solo_or_self_only: bool = False,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Find the logged-in user's per_person row.
    Returns (per_person_entry, match_reason).

    For solo/self-only meetings, a single per_person row (or the only dialog
    speaker) is treated as self so Area Personale still updates.
    """
    per_person = analysis.get("per_person") if isinstance(analysis, dict) else None
    if not isinstance(per_person, list) or not per_person:
        if solo_or_self_only:
            # Empty analysis but known solo note — synthesize a minimal self row.
            smap = speaker_contact_map if isinstance(speaker_contact_map, dict) else {}
            label = next(
                (str(k) for k in smap.keys() if k and not str(k).startswith("__")),
                "Speaker 1",
            )
            return {
                "speaker_label": label,
                "display_name": user_full_name or label,
                "share_percent": 100.0,
                "topics": [],
                "style_behavior": [],
            }, "solo_synthetic"
        return None, None

    self_cid = _clean(personal_area.get("self_contact_id"))
    smap = speaker_contact_map if isinstance(speaker_contact_map, dict) else {}
    labels_for_self: List[str] = []
    if self_cid:
        for label, cid in smap.items():
            if str(label).startswith("__"):
                continue
            if str(cid) == self_cid:
                labels_for_self.append(str(label))

    # Per-meeting explicit speaker label override
    label_map = personal_area.get("self_speaker_labels") if isinstance(personal_area.get("self_speaker_labels"), dict) else {}
    if meeting_id and label_map.get(str(meeting_id)):
        want = _norm_name(str(label_map[str(meeting_id)]))
        for p in per_person:
            if not isinstance(p, dict):
                continue
            if _norm_name(str(p.get("speaker_label") or "")) == want or _norm_name(str(p.get("display_name") or "")) == want:
                return p, "self_speaker_label"

    if labels_for_self:
        label_set = {_norm_name(x) for x in labels_for_self}
        for p in per_person:
            if not isinstance(p, dict):
                continue
            if _norm_name(str(p.get("speaker_label") or "")) in label_set:
                return p, "self_contact_map"
            # display may be contact name
            if _norm_name(str(p.get("display_name") or "")) in label_set:
                return p, "self_contact_map"

    # Name match against user.full_name (display_name or speaker_label)
    uname = _norm_name(user_full_name or "")
    if uname and len(uname) >= 3:
        for p in per_person:
            if not isinstance(p, dict):
                continue
            dname = _norm_name(str(p.get("display_name") or ""))
            slabel = _norm_name(str(p.get("speaker_label") or ""))
            for candidate in (dname, slabel):
                if not candidate or candidate.startswith("speaker "):
                    continue
                if uname in candidate or candidate in uname:
                    return p, "full_name"

    # Solo / self-only: single speaker row → self (Personal Area only)
    if solo_or_self_only:
        real_rows = [p for p in per_person if isinstance(p, dict)]
        if len(real_rows) == 1:
            return real_rows[0], "solo_single_speaker"
        # Prefer the row with highest talk share when diarization split self oddly
        if real_rows:
            best = max(
                real_rows,
                key=lambda p: float(p.get("share_percent") or 0),
            )
            return best, "solo_dominant_speaker"

    return None, None


def _extract_strengths_gaps(entry: Dict[str, Any], meeting_id: str) -> Tuple[List[Dict], List[Dict]]:
    strengths: List[Dict[str, Any]] = []
    gaps: List[Dict[str, Any]] = []
    for s in entry.get("style_behavior") or []:
        text = _clean(s)
        if not text:
            continue
        low = text.lower()
        if any(k in low for k in ("chiaro", "assertiv", "ascolt", "collabor", "struttur", "empatic", "leadership", "lead")):
            strengths.append({"text": text, "meeting_ids": [meeting_id]})
        elif any(k in low for k in ("interromp", "vago", "difensiv", "monopol", "evasiv", "poco", "manca", "debole")):
            gaps.append({"text": text, "meeting_ids": [meeting_id]})
        else:
            # Neutral style cues → treat as strength candidates sparingly
            if len(strengths) < 2:
                strengths.append({"text": text, "meeting_ids": [meeting_id]})
    influence = _clean(entry.get("influence")).lower()
    if influence == "leads":
        strengths.append({"text": "Guida la conversazione (influenza alta)", "meeting_ids": [meeting_id]})
    elif influence == "follows":
        gaps.append({"text": "Segue più che guidare — opportunità di maggiore assertività", "meeting_ids": [meeting_id]})
    dm = _clean(entry.get("decision_making_style"))
    if dm:
        strengths.append({"text": f"Stile decisionale: {dm}", "meeting_ids": [meeting_id]})
    return strengths[:5], gaps[:5]


def _merge_evidence_items(items: List[Dict[str, Any]], limit: int = 5) -> List[Dict[str, Any]]:
    by_text: Dict[str, Dict[str, Any]] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        key = _norm_name(str(it.get("text") or ""))
        if not key:
            continue
        if key not in by_text:
            by_text[key] = {"text": it.get("text"), "meeting_ids": list(it.get("meeting_ids") or [])}
        else:
            mids = list(by_text[key].get("meeting_ids") or [])
            for mid in it.get("meeting_ids") or []:
                if mid not in mids:
                    mids.append(mid)
            by_text[key]["meeting_ids"] = mids[:8]
    return list(by_text.values())[:limit]


def _deterministic_meeting_insight(
    *,
    entry: Dict[str, Any],
    meeting_title: str,
    meeting_id: str,
    prev_insight: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    share = entry.get("share_percent")
    try:
        share_f = float(share) if share is not None else None
    except (TypeError, ValueError):
        share_f = None
    topics = [ _clean(t) for t in (entry.get("topics") or []) if _clean(t)][:3]
    style = [ _clean(s) for s in (entry.get("style_behavior") or []) if _clean(s)][:2]
    parts = []
    if share_f is not None:
        parts.append(f"Nella riunione «{meeting_title or 'Senza titolo'}» hai parlato circa {share_f:.0f}% del tempo.")
    if topics:
        parts.append("Temi toccati: " + ", ".join(topics) + ".")
    if style:
        parts.append("Stile osservato: " + "; ".join(style) + ".")
    if prev_insight and prev_insight.get("meeting_id") and prev_insight.get("meeting_id") != meeting_id:
        parts.append("Rispetto all'ultima riunione, aggiorna il focus sul follow-through degli impegni presi.")
    delta = " ".join(parts) if parts else "Evidenza insufficiente per un delta dettagliato."
    actions: List[str] = []
    if share_f is not None and share_f > 55:
        actions.append(
            "Nella prossima riunione lascia più spazio agli altri (obiettivo quota di parola < 45%)."
        )
    elif share_f is not None and share_f < 20:
        actions.append("Prepara 2 interventi strutturati (tesi + prova) per aumentare presenza senza monopolizzare.")
    if style:
        actions.append(f"Lavora su: {style[0]}.")
    actions.append("Chiudi la prossima riunione con 1 next action chiara e scadenza.")
    return {
        "meeting_id": meeting_id,
        "meeting_title": meeting_title or "Riunione",
        "delta": delta,
        "next_actions": actions[:3],
        "created_at": _now_iso(),
        "source": "deterministic",
    }


async def _openrouter_json(prompt: str, system: str, max_tokens: int = 1200) -> Optional[Dict[str, Any]]:
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return None
    from app.services.meeting_analysis_service import _extract_json_dict_from_text, _openrouter_models

    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = _clean(getattr(settings, "OPENROUTER_SITE_URL", ""))
    app_name = _clean(getattr(settings, "OPENROUTER_APP_NAME", "")) or "OSINT Personal Area"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    for model in _openrouter_models()[:3]:
        try:
            t0 = time.monotonic()
            async with httpx.AsyncClient(timeout=45.0) as client:
                r = await client.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.2,
                        "max_tokens": max_tokens,
                        **openrouter_usage_payload(),
                    },
                )
                if r.status_code >= 400:
                    _log.warning("personal_area OpenRouter %s status=%s", model, r.status_code)
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=r.json().get("usage"),
                    module="personal_area",
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
                content = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        _clean(p.get("text")) for p in content if isinstance(p, dict) and _clean(p.get("text"))
                    )
                parsed = _extract_json_dict_from_text(_clean(content))
                if parsed:
                    return parsed
        except Exception as exc:
            _log.warning("personal_area OpenRouter error model=%s: %s", model, exc)
    return None


async def _llm_meeting_insight(
    *,
    entry: Dict[str, Any],
    meeting_title: str,
    meeting_id: str,
    prev_insight: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    fallback = _deterministic_meeting_insight(
        entry=entry,
        meeting_title=meeting_title,
        meeting_id=meeting_id,
        prev_insight=prev_insight,
    )
    system = (
        "Sei un coach di comunicazione per professionisti politici/business. "
        "Rispondi SOLO con JSON valido in italiano. Niente diagnosi cliniche. "
        "Ogni insight deve citare evidenze dalla riunione. Schema: "
        '{"delta":"string","next_actions":["string","string","string"]}'
    )
    prompt = json.dumps(
        {
            "meeting_id": meeting_id,
            "meeting_title": meeting_title,
            "self_per_person": entry,
            "previous_insight": prev_insight,
            "focus": "comunicazione, chiarezza, negoziazione, follow-through",
        },
        ensure_ascii=False,
    )
    parsed = await _openrouter_json(prompt, system, max_tokens=800)
    if not parsed:
        return fallback
    delta = _clean(parsed.get("delta")) or fallback["delta"]
    actions = [ _clean(a) for a in (parsed.get("next_actions") or []) if _clean(a)][:3]
    if not actions:
        actions = fallback["next_actions"]
    return {
        "meeting_id": meeting_id,
        "meeting_title": meeting_title or "Riunione",
        "delta": delta,
        "next_actions": actions,
        "created_at": _now_iso(),
        "source": "llm",
    }


def _nudge_goal_progress(goals: List[Dict[str, Any]], entry: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not goals:
        return goals
    goal = dict(goals[0])
    progress = int(goal.get("progress") or 0)
    share = entry.get("share_percent")
    try:
        share_f = float(share) if share is not None else None
    except (TypeError, ValueError):
        share_f = None
    bump = 2
    if share_f is not None and 25 <= share_f <= 50:
        bump = 5
    goal["progress"] = min(100, progress + bump)
    step_n = int(goal.get("current_step") or 1)
    steps = list(goal.get("steps") or [])
    for i, st in enumerate(steps):
        if not isinstance(st, dict):
            continue
        st = dict(st)
        idx = i + 1
        if idx < step_n:
            st["status"] = "done"
        elif idx == step_n:
            st["status"] = "current"
        else:
            st["status"] = "pending"
        steps[i] = st
    if goal["progress"] >= step_n * 20 and step_n < 5:
        goal["current_step"] = step_n + 1
        for i, st in enumerate(steps):
            idx = i + 1
            st["status"] = "done" if idx < goal["current_step"] else ("current" if idx == goal["current_step"] else "pending")
    goal["steps"] = steps
    return [goal] + list(goals[1:])


async def refresh_personal_area_after_meeting(
    db: AsyncSession,
    *,
    user_id: UUID,
    meeting_id: UUID,
    analysis: Optional[Dict[str, Any]] = None,
    meeting_title: Optional[str] = None,
    speaker_contact_map: Optional[Dict[str, Any]] = None,
    solo_or_self_only: Optional[bool] = None,
) -> bool:
    """Event-driven update after analyze / Plaud. No-op if self speaker not identified.

    Solo/self-only meetings still update Area Personale when the single speaker
    can be treated as self (or self_contact_id is already linked).
    Auto-ensures the self twin contact so multi-party meetings can resolve by
    name / map without a personal-area picker.
    """
    try:
        user = await db.get(User, user_id)
        if not user:
            return False
        full_name = user.full_name
        area = await ensure_self_contact(db, user)
        # Re-load after ensure (may have committed)
        user = await db.get(User, user_id)
        if not user:
            return False
        area = get_personal_area_from_settings(user.settings)

        if analysis is None:
            ar = await db.execute(
                sa_text(
                    "SELECT data FROM meeting_analysis "
                    "WHERE meeting_id = :mid ORDER BY created_at DESC LIMIT 1"
                ),
                {"mid": str(meeting_id)},
            )
            arow = ar.fetchone()
            if not arow and not solo_or_self_only:
                return False
            data = arow[0] if arow else {}
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except Exception:
                    data = {}
            analysis = data if isinstance(data, dict) else {}

        diarized = None
        if speaker_contact_map is None or meeting_title is None or solo_or_self_only is None:
            mr = await db.execute(
                sa_text(
                    "SELECT title, speaker_contact_map, transcription_diarized "
                    "FROM meetings WHERE id = :mid"
                ),
                {"mid": str(meeting_id)},
            )
            mrow = mr.fetchone()
            if mrow:
                if meeting_title is None:
                    meeting_title = mrow[0]
                if speaker_contact_map is None:
                    speaker_contact_map = mrow[1] if isinstance(mrow[1], dict) else {}
                diarized = mrow[2] if isinstance(mrow[2], dict) else {}
                if solo_or_self_only is None and isinstance(diarized, dict):
                    plaud = diarized.get("plaud") if isinstance(diarized.get("plaud"), dict) else {}
                    if plaud.get("solo_or_self_only"):
                        solo_or_self_only = True

        if solo_or_self_only is None:
            try:
                from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

                solo_or_self_only, _ = is_solo_or_self_only_meeting(
                    diarized=diarized if isinstance(diarized, dict) else {},
                    speaker_contact_map=speaker_contact_map,
                    self_contact_id=area.get("self_contact_id"),
                    user_full_name=full_name,
                )
            except Exception:
                solo_or_self_only = False

        entry, reason = resolve_self_per_person(
            analysis=analysis or {},
            speaker_contact_map=speaker_contact_map,
            personal_area=area,
            user_full_name=full_name,
            meeting_id=str(meeting_id),
            solo_or_self_only=bool(solo_or_self_only),
        )
        if not entry:
            _log.info(
                "personal_area skip meeting=%s user=%s (self speaker not resolved)",
                meeting_id,
                user_id,
            )
            return False

        mid = str(meeting_id)
        strengths, gaps = _extract_strengths_gaps(entry, mid)
        snap = dict(area.get("snapshot") or {})
        prev_strengths = list(snap.get("strengths") or [])
        prev_gaps = list(snap.get("gaps") or [])
        evidence = list(snap.get("evidence_meeting_ids") or [])
        if mid not in evidence:
            evidence.append(mid)
        evidence = evidence[-20:]

        talk_vals = []
        if snap.get("talk_ratio_avg") is not None:
            try:
                talk_vals.append(float(snap["talk_ratio_avg"]))
            except (TypeError, ValueError):
                pass
        try:
            if entry.get("share_percent") is not None:
                talk_vals.append(float(entry["share_percent"]))
        except (TypeError, ValueError):
            pass

        situazione_bits = []
        share = entry.get("share_percent")
        if share is not None:
            situazione_bits.append(f"Ultima quota di parola ~{float(share):.0f}%.")
        topics = [ _clean(t) for t in (entry.get("topics") or []) if _clean(t)][:3]
        if topics:
            situazione_bits.append("Focus recente: " + ", ".join(topics) + ".")
        reason_it = humanize_match_reason(reason)
        if reason_it:
            situazione_bits.append(f"Riconosciuto come te ({reason_it}).")

        snap.update(
            {
                "updated_at": _now_iso(),
                "meetings_count": len(evidence),
                "strengths": _merge_evidence_items(prev_strengths + strengths),
                "gaps": _merge_evidence_items(prev_gaps + gaps),
                "situazione": " ".join(situazione_bits),
                "talk_ratio_avg": round(sum(talk_vals) / len(talk_vals), 1) if talk_vals else None,
                "evidence_meeting_ids": evidence,
            }
        )
        area["snapshot"] = snap
        area["setup_needed"] = not bool(area.get("self_contact_id")) and not area.get(
            "self_speaker_labels"
        )

        prev_insight = area.get("last_meeting_insight") if isinstance(area.get("last_meeting_insight"), dict) else None
        insight = await _llm_meeting_insight(
            entry=entry,
            meeting_title=meeting_title or "Riunione",
            meeting_id=mid,
            prev_insight=prev_insight,
        )
        area["last_meeting_insight"] = insight
        area["next_steps"] = [
            {"text": a, "due_week": "questa settimana", "meeting_id": mid}
            for a in (insight.get("next_actions") or [])[:3]
        ]
        area["goals"] = _nudge_goal_progress(list(area.get("goals") or []), entry)
        path = dict(area.get("path") or {})
        path["situazione"] = snap["situazione"]
        if not path.get("ai_insight") or path.get("version", 0) == 0:
            path["ai_insight"] = insight.get("delta") or path.get("ai_insight")
        area["path"] = path
        if normalize_personal_links(area.get("personal_links")):
            area = await _apply_personal_links_to_situazione(area)

        # If we resolved self by name but speaker map lacked the link, persist it
        # so future multi-party analyzes hit self_contact_map without a picker.
        self_cid = _clean(area.get("self_contact_id"))
        if self_cid and entry and reason in {"full_name", "solo_single_speaker", "solo_dominant_speaker", "solo_synthetic"}:
            label = _clean(entry.get("speaker_label"))
            if label and isinstance(speaker_contact_map, dict):
                smap = dict(speaker_contact_map)
                if smap.get(label) != self_cid:
                    smap[label] = self_cid
                    try:
                        await db.execute(
                            sa_text(
                                "UPDATE meetings SET speaker_contact_map = CAST(:smap AS jsonb) "
                                "WHERE id = :mid AND created_by = :uid"
                            ),
                            {"smap": json.dumps(smap), "mid": mid, "uid": str(user_id)},
                        )
                    except Exception:
                        _log.debug("could not persist self speaker map for meeting %s", mid, exc_info=True)

        await persist_personal_area(db, user, area)
        # Same meeting-intel pipeline as contacts — including solo/self-only notes.
        try:
            await enrich_self_twin_psychometrics(
                db,
                user,
                meeting_id=mid,
                run_extraction=False,
            )
        except Exception:
            _log.debug("self twin psychometric enrich skipped after meeting %s", mid, exc_info=True)
        _log.info("personal_area refreshed user=%s meeting=%s reason=%s", user_id, meeting_id, reason)
        return True
    except Exception as exc:
        _log.warning("refresh_personal_area_after_meeting failed: %s", exc, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
        return False


def _meeting_solo_flag(
    *,
    diarized: Any,
    speaker_contact_map: Any,
    self_contact_id: Optional[str],
    user_full_name: Optional[str],
) -> bool:
    diar = diarized if isinstance(diarized, dict) else {}
    plaud = diar.get("plaud") if isinstance(diar.get("plaud"), dict) else {}
    if plaud.get("solo_or_self_only"):
        return True
    try:
        from app.services.plaud_speaker_identity import is_solo_or_self_only_meeting

        return bool(
            is_solo_or_self_only_meeting(
                diarized=diar,
                speaker_contact_map=speaker_contact_map if isinstance(speaker_contact_map, dict) else {},
                self_contact_id=self_contact_id,
                user_full_name=user_full_name,
            )[0]
        )
    except Exception:
        return False


async def rebuild_snapshot_from_meetings(db: AsyncSession, user: User) -> Dict[str, Any]:
    """Manual / lazy twin refresh: re-aggregate meetings where self speaker is identifiable.

    Includes solo/self-only notes (Plaud memos) even without a linked self_contact_id,
    and solo transcripts that still lack a full analysis (synthetic self row).
    Auto-ensures the self twin contact first so multi-party rows can resolve.
    """
    area = await ensure_self_contact(db, user)
    user = await db.get(User, user.id) or user
    area = get_personal_area_from_settings(user.settings)
    self_cid = _clean(area.get("self_contact_id"))

    rows = await db.execute(
        sa_text(
            "SELECT m.id, m.title, m.start_time, m.speaker_contact_map, "
            "m.transcription_diarized, m.transcription, ma.data "
            "FROM meetings m "
            "LEFT JOIN LATERAL ("
            "  SELECT data FROM meeting_analysis "
            "  WHERE meeting_id = m.id ORDER BY created_at DESC LIMIT 1"
            ") ma ON true "
            "WHERE m.created_by = :uid "
            "AND ("
            "  ma.data IS NOT NULL "
            "  OR length(trim(coalesce(m.transcription, ''))) > 40 "
            "  OR (m.transcription_diarized->'plaud'->>'solo_or_self_only') = 'true'"
            ") "
            "ORDER BY m.start_time DESC NULLS LAST "
            "LIMIT 60"
        ),
        {"uid": str(user.id)},
    )
    meetings = rows.fetchall()
    all_strengths: List[Dict[str, Any]] = []
    all_gaps: List[Dict[str, Any]] = []
    evidence: List[str] = []
    talk_vals: List[float] = []
    last_entry = None
    last_title = None
    last_mid = None
    last_reason = None

    for mid, title, _start, smap, diarized, transcription, data in meetings:
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except Exception:
                data = None
        analysis = data if isinstance(data, dict) else {}
        smap_dict = smap if isinstance(smap, dict) else {}
        is_solo = _meeting_solo_flag(
            diarized=diarized,
            speaker_contact_map=smap_dict,
            self_contact_id=self_cid or None,
            user_full_name=user.full_name,
        )
        # Empty memo flagged solo with no transcript — still count as personal note
        if not analysis and not _clean(transcription) and not is_solo:
            continue
        entry, reason = resolve_self_per_person(
            analysis=analysis or {"per_person": []},
            speaker_contact_map=smap_dict,
            personal_area=area,
            user_full_name=user.full_name,
            meeting_id=str(mid),
            solo_or_self_only=is_solo,
        )
        if not entry:
            continue
        mid_s = str(mid)
        evidence.append(mid_s)
        s, g = _extract_strengths_gaps(entry, mid_s)
        all_strengths.extend(s)
        all_gaps.extend(g)
        try:
            if entry.get("share_percent") is not None:
                talk_vals.append(float(entry["share_percent"]))
        except (TypeError, ValueError):
            pass
        if last_entry is None:
            last_entry = entry
            last_title = title
            last_mid = mid_s
            last_reason = reason

    snap = dict(area.get("snapshot") or {})
    if evidence:
        sit_bits = [f"Analizzati {len(evidence)} incontri con la tua voce."]
        if talk_vals:
            sit_bits.append(
                f"Quota di parola media ~{round(sum(talk_vals) / len(talk_vals), 0):.0f}%."
            )
        reason_it = humanize_match_reason(last_reason)
        if reason_it:
            sit_bits.append(f"Ultima evidenza: {reason_it}.")
        situazione = " ".join(sit_bits)
    else:
        situazione = (
            "Nessuna riunione con speaker collegato. Usa «Sono io» sulla mappa speaker."
        )
    snap.update(
        {
            "updated_at": _now_iso(),
            "meetings_count": len(evidence),
            "strengths": _merge_evidence_items(all_strengths),
            "gaps": _merge_evidence_items(all_gaps),
            "talk_ratio_avg": round(sum(talk_vals) / len(talk_vals), 1) if talk_vals else None,
            "evidence_meeting_ids": list(reversed(evidence))[-20:],
            "situazione": situazione,
        }
    )
    area["snapshot"] = snap
    area["setup_needed"] = not bool(area.get("self_contact_id")) and not area.get(
        "self_speaker_labels"
    )
    if last_entry and last_mid:
        insight = await _llm_meeting_insight(
            entry=last_entry,
            meeting_title=last_title or "Riunione",
            meeting_id=last_mid,
            prev_insight=area.get("last_meeting_insight")
            if isinstance(area.get("last_meeting_insight"), dict)
            else None,
        )
        area["last_meeting_insight"] = insight
        area["next_steps"] = [
            {"text": a, "due_week": "questa settimana", "meeting_id": last_mid}
            for a in (insight.get("next_actions") or [])[:3]
        ]
    path = dict(area.get("path") or {})
    path["situazione"] = snap["situazione"]
    area["path"] = path
    area = await _apply_personal_links_to_situazione(area)
    saved = await persist_personal_area(db, user, area)
    # Full twin refresh also runs contact-style psychometric enrichment for self.
    try:
        await enrich_self_twin_psychometrics(
            db,
            user,
            meeting_id=None,
            run_extraction=True,
        )
    except Exception:
        _log.debug("self twin psychometric enrich skipped on rebuild", exc_info=True)
    return saved


async def _apply_personal_links_to_situazione(area: Dict[str, Any]) -> Dict[str, Any]:
    """Refine Situazione attuale using saved personal_links (deterministic + optional LLM)."""
    links = normalize_personal_links(area.get("personal_links"))
    area["personal_links"] = links
    snap = dict(area.get("snapshot") or {})
    fingerprint = _personal_links_fingerprint(links)
    snap["personal_links_fingerprint"] = fingerprint
    base_sit = _clean(snap.get("situazione")) or _clean((area.get("path") or {}).get("situazione"))
    if not links:
        area["snapshot"] = snap
        return area

    link_line = "Link personali: " + "; ".join(links[:8]) + "."
    fallback = (base_sit + " " + link_line).strip() if base_sit else link_line

    system = (
        "Sei un coach di comunicazione. Rispondi SOLO con JSON in italiano. Schema: "
        '{"situazione":"string"}. Integra evidenze dalle riunioni e i link personali '
        "(profilo, sito, social) in 2–4 frasi. Niente diagnosi cliniche."
    )
    prompt = json.dumps(
        {
            "situazione_corrente": base_sit,
            "personal_links": links,
            "snapshot": {
                "meetings_count": snap.get("meetings_count"),
                "talk_ratio_avg": snap.get("talk_ratio_avg"),
                "strengths": (snap.get("strengths") or [])[:3],
                "gaps": (snap.get("gaps") or [])[:3],
            },
            "last_meeting_insight": area.get("last_meeting_insight"),
        },
        ensure_ascii=False,
    )
    parsed = await _openrouter_json(prompt, system, max_tokens=600)
    situazione = _clean((parsed or {}).get("situazione")) if parsed else ""
    if not situazione:
        situazione = fallback
    snap["situazione"] = situazione
    snap["updated_at"] = _now_iso()
    snap["personal_links_fingerprint"] = fingerprint
    area["snapshot"] = snap
    path = dict(area.get("path") or {})
    path["situazione"] = situazione
    area["path"] = path
    return area


async def save_personal_links_and_refresh(
    db: AsyncSession,
    user: User,
    links: Any,
) -> Dict[str, Any]:
    """Persist personal_links then rebuild Situazione attuale from meetings + links."""
    area = get_personal_area_from_settings(user.settings)
    area["personal_links"] = normalize_personal_links(links)
    # Clear lazy cooldown so save always refreshes
    area["lazy_enrich_attempted_at"] = None
    await persist_personal_area(db, user, area)
    # Reload user settings after persist
    await db.refresh(user)
    rebuilt = await rebuild_snapshot_from_meetings(db, user)
    return rebuilt


def _default_path_steps_from_gaps(gaps: List[Dict[str, Any]], strengths: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    gap_texts = [ _clean(g.get("text")) for g in gaps if _clean(g.get("text"))]
    strength_texts = [ _clean(s.get("text")) for s in strengths if _clean(s.get("text"))]
    titles = [
        ("Ascolto e presenza", gap_texts[0] if gap_texts else "Riduci interruzioni e ascolta prima di rispondere."),
        ("Chiarezza", "Una tesi + due prove in ogni intervento chiave."),
        ("Negoziazione", gap_texts[1] if len(gap_texts) > 1 else "Riformula obiezioni prima di proporre."),
        ("Follow-through", "Impegno concreto + scadenza a fine riunione."),
        ("Influenza bilanciata", strength_texts[0] if strength_texts else "Mantieni quota di parola 30–45% e guida decisioni."),
    ]
    steps = []
    for i, (title, desc) in enumerate(titles, start=1):
        steps.append(
            {
                "id": str(i),
                "title": title,
                "description": desc,
                "status": "current" if i == 1 else "pending",
                "activities": [desc],
            }
        )
    return steps


async def recalculate_path(db: AsyncSession, user: User, *, force: bool = False) -> Tuple[Dict[str, Any], Optional[str]]:
    """
    Expensive path rewrite. Rate-limited to PATH_RECALC_COOLDOWN unless force (superuser/tests).
    Returns (area, error_message).
    """
    area = get_personal_area_from_settings(user.settings)
    last = _parse_iso(area.get("path_recalc_at"))
    if last and not force:
        if datetime.now(timezone.utc) - last < PATH_RECALC_COOLDOWN:
            remaining = PATH_RECALC_COOLDOWN - (datetime.now(timezone.utc) - last)
            hours = max(1, int(remaining.total_seconds() // 3600))
            return area, f"Ricalcolo disponibile tra circa {hours} ore."

    snap = area.get("snapshot") or {}
    strengths = snap.get("strengths") or []
    gaps = snap.get("gaps") or []
    last_insight = area.get("last_meeting_insight")

    system = (
        "Sei un coach di sviluppo comunicativo. JSON only, italiano. Schema: "
        '{"situazione":"string","ai_insight":"string","goal_title":"string",'
        '"steps":[{"title":"string","description":"string","activities":["string"]}],'
        '"next_steps":[{"text":"string","due_week":"questa settimana"}]}'
        " Esattamente 5 steps. Evidence-first, no salute/sport, no diagnosi."
    )
    prompt = json.dumps(
        {
            "snapshot": snap,
            "last_meeting_insight": last_insight,
            "current_goal": (area.get("goals") or [None])[0],
            "personal_links": normalize_personal_links(area.get("personal_links")),
        },
        ensure_ascii=False,
    )
    parsed = await _openrouter_json(prompt, system, max_tokens=1600)

    goal = dict((area.get("goals") or [{}])[0] or {})
    if parsed:
        steps_in = parsed.get("steps") if isinstance(parsed.get("steps"), list) else []
        steps = []
        for i, st in enumerate(steps_in[:5], start=1):
            if not isinstance(st, dict):
                continue
            steps.append(
                {
                    "id": str(i),
                    "title": _clean(st.get("title")) or f"Tappa {i}",
                    "description": _clean(st.get("description")),
                    "status": "current" if i == 1 else "pending",
                    "activities": [ _clean(a) for a in (st.get("activities") or []) if _clean(a)][:4]
                    or [_clean(st.get("description"))],
                }
            )
        if len(steps) < 5:
            steps = _default_path_steps_from_gaps(gaps, strengths)
        situazione = _clean(parsed.get("situazione")) or snap.get("situazione") or ""
        ai_insight = _clean(parsed.get("ai_insight")) or ""
        if _clean(parsed.get("goal_title")):
            goal["title"] = _clean(parsed.get("goal_title"))
        ns = []
        for n in parsed.get("next_steps") or []:
            if isinstance(n, dict) and _clean(n.get("text")):
                ns.append(
                    {
                        "text": _clean(n.get("text")),
                        "due_week": _clean(n.get("due_week")) or "questa settimana",
                        "meeting_id": (last_insight or {}).get("meeting_id"),
                    }
                )
        if ns:
            area["next_steps"] = ns[:3]
    else:
        steps = _default_path_steps_from_gaps(gaps, strengths)
        situazione = snap.get("situazione") or "Situazione basata sulle ultime riunioni."
        ai_insight = (
            (last_insight or {}).get("delta")
            or "Percorso ricalcolato in modalità deterministica (AI non disponibile)."
        )

    goal["steps"] = steps
    goal["current_step"] = 1
    goal["progress"] = int(goal.get("progress") or 0)
    if not goal.get("id"):
        goal["id"] = str(uuid.uuid4())
    if not goal.get("title"):
        goal["title"] = DEFAULT_GOAL_TITLE
    area["goals"] = [goal] + list((area.get("goals") or [])[1:])
    path_version = int((area.get("path") or {}).get("version") or 0) + 1
    area["path"] = {
        "version": path_version,
        "computed_at": _now_iso(),
        "ai_insight": ai_insight,
        "situazione": situazione,
    }
    area["path_recalc_at"] = _now_iso()
    saved = await persist_personal_area(db, user, area)
    return saved, None


def _split_account_name(full_name: Optional[str], email: Optional[str] = None) -> Tuple[str, str]:
    """Derive (first_name, last_name) for the self twin contact."""
    parts = [p for p in _clean(full_name).split() if p]
    if parts:
        return parts[0], " ".join(parts[1:])
    local = _clean(email).split("@")[0] if email else ""
    local = re.sub(r"[._+\-]+", " ", local).strip()
    bits = [p for p in local.split() if p]
    if bits:
        first = bits[0][:1].upper() + bits[0][1:] if bits[0] else "Io"
        last = " ".join(bits[1:])
        return first, last
    return "Io", ""


def _strip_setup_next_steps(area: Dict[str, Any]) -> None:
    """Drop placeholder «Collega la tua voce» steps once self is linked."""
    steps = area.get("next_steps")
    if not isinstance(steps, list) or not steps:
        return
    cleaned = [
        s
        for s in steps
        if isinstance(s, dict) and "collega la tua voce" not in _clean(s.get("text")).lower()
    ]
    if len(cleaned) == len(steps):
        return
    area["next_steps"] = cleaned or [
        {
            "text": "Analizza una riunione: il twin si aggiorna automaticamente con la tua voce.",
            "due_week": "questa settimana",
            "meeting_id": None,
        }
    ]


async def _find_existing_self_contact_id(db: AsyncSession, user: User) -> Optional[str]:
    """Locate an existing self twin contact (flag, then name/email match)."""
    uid = str(user.id)
    flagged = await db.execute(
        sa_text(
            "SELECT id FROM contacts WHERE created_by = :uid "
            "AND (profile_data->>'is_self_twin') = 'true' "
            "ORDER BY updated_at DESC NULLS LAST LIMIT 1"
        ),
        {"uid": uid},
    )
    row = flagged.fetchone()
    if row:
        return str(row[0])

    first, last = _split_account_name(user.full_name, getattr(user, "email", None))
    if first and first.lower() != "io":
        if last:
            named = await db.execute(
                sa_text(
                    "SELECT id FROM contacts WHERE created_by = :uid "
                    "AND lower(trim(coalesce(first_name, ''))) = lower(:fn) "
                    "AND lower(trim(coalesce(last_name, ''))) = lower(:ln) "
                    "ORDER BY updated_at DESC NULLS LAST LIMIT 1"
                ),
                {"uid": uid, "fn": first, "ln": last},
            )
        else:
            named = await db.execute(
                sa_text(
                    "SELECT id FROM contacts WHERE created_by = :uid "
                    "AND lower(trim(coalesce(first_name, ''))) = lower(:fn) "
                    "AND trim(coalesce(last_name, '')) = '' "
                    "ORDER BY updated_at DESC NULLS LAST LIMIT 1"
                ),
                {"uid": uid, "fn": first},
            )
        nrow = named.fetchone()
        if nrow:
            return str(nrow[0])

    email = _clean(getattr(user, "email", None)).lower()
    if email:
        er = await db.execute(
            sa_text(
                "SELECT id FROM contacts WHERE created_by = :uid "
                "AND lower(trim(coalesce(email, ''))) = :email "
                "ORDER BY updated_at DESC NULLS LAST LIMIT 1"
            ),
            {"uid": uid, "email": email},
        )
        erow = er.fetchone()
        if erow:
            return str(erow[0])
    return None


async def ensure_self_contact(db: AsyncSession, user: User) -> Dict[str, Any]:
    """
    Auto-resolve the personal twin contact for the logged-in user.

    Prefer existing self_contact_id → is_self_twin contact → name/email match →
    create «Io» / account-name contact. Does not require a contact-book picker.
    """
    area = get_personal_area_from_settings(user.settings)
    existing_cid = _clean(area.get("self_contact_id"))
    if existing_cid:
        cr = await db.execute(
            sa_text("SELECT id FROM contacts WHERE id = :cid AND created_by = :uid"),
            {"cid": existing_cid, "uid": str(user.id)},
        )
        if cr.fetchone():
            if area.get("setup_needed"):
                area["setup_needed"] = False
                _strip_setup_next_steps(area)
                return await persist_personal_area(db, user, area)
            return area
        area["self_contact_id"] = None

    contact_id = await _find_existing_self_contact_id(db, user)
    if not contact_id:
        from app.models.contact import Contact

        first, last = _split_account_name(user.full_name, getattr(user, "email", None))
        contact = Contact(
            first_name=first,
            last_name=last or None,
            email=_clean(getattr(user, "email", None)) or None,
            profile_data={"is_self_twin": True},
            confidence_level="black",
            enrichment_status="manual",
            created_by=user.id,
            notes="Twin personale (auto)",
        )
        db.add(contact)
        await db.flush()
        contact_id = str(contact.id)

    return await link_self_speaker(db, user, contact_id=contact_id)


async def link_self_speaker(
    db: AsyncSession,
    user: User,
    *,
    contact_id: Optional[str] = None,
    meeting_id: Optional[str] = None,
    speaker_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Store self_contact_id and/or per-meeting speaker label ('Sono io')."""
    area = get_personal_area_from_settings(user.settings)
    if contact_id:
        # Validate contact belongs to user
        cr = await db.execute(
            sa_text("SELECT id FROM contacts WHERE id = :cid AND created_by = :uid"),
            {"cid": str(contact_id), "uid": str(user.id)},
        )
        if not cr.fetchone():
            raise ValueError("Contatto non trovato")
        area["self_contact_id"] = str(contact_id)
        # Mark contact so list can hide it
        await db.execute(
            sa_text(
                "UPDATE contacts SET profile_data = "
                "COALESCE(profile_data, '{}'::jsonb) || '{\"is_self_twin\": true}'::jsonb "
                "WHERE id = :cid"
            ),
            {"cid": str(contact_id)},
        )
    if meeting_id and speaker_label:
        labels = dict(area.get("self_speaker_labels") or {})
        labels[str(meeting_id)] = _clean(speaker_label)
        area["self_speaker_labels"] = labels
        # Also map speaker → self_contact on the meeting if we have a contact
        if area.get("self_contact_id"):
            mr = await db.execute(
                sa_text("SELECT speaker_contact_map FROM meetings WHERE id = :mid AND created_by = :uid"),
                {"mid": str(meeting_id), "uid": str(user.id)},
            )
            mrow = mr.fetchone()
            if mrow is not None:
                smap = dict(mrow[0] or {}) if isinstance(mrow[0], dict) else {}
                smap[_clean(speaker_label)] = area["self_contact_id"]
                await db.execute(
                    sa_text("UPDATE meetings SET speaker_contact_map = CAST(:smap AS jsonb) WHERE id = :mid"),
                    {"smap": json.dumps(smap), "mid": str(meeting_id)},
                )
    area["setup_needed"] = not bool(area.get("self_contact_id")) and not area.get("self_speaker_labels")
    if not area["setup_needed"]:
        _strip_setup_next_steps(area)
    saved = await persist_personal_area(db, user, area)
    return saved


def self_contact_id_for_user(user: User) -> Optional[str]:
    area = get_personal_area_from_settings(user.settings)
    cid = area.get("self_contact_id")
    return str(cid) if cid else None


async def _ensure_self_meeting_participant(
    db: AsyncSession,
    *,
    meeting_id: str,
    self_contact_id: str,
) -> None:
    """Guarantee self twin appears in meeting_participants so intel aggregation finds the row."""
    try:
        existing = await db.execute(
            sa_text(
                "SELECT 1 FROM meeting_participants "
                "WHERE meeting_id = :mid AND contact_id = :cid LIMIT 1"
            ),
            {"mid": str(meeting_id), "cid": str(self_contact_id)},
        )
        if existing.fetchone():
            return
        await db.execute(
            sa_text(
                "INSERT INTO meeting_participants (meeting_id, contact_id) "
                "VALUES (:mid, :cid) "
                "ON CONFLICT DO NOTHING"
            ),
            {
                "mid": str(meeting_id),
                "cid": str(self_contact_id),
            },
        )
        await db.commit()
    except Exception:
        _log.debug(
            "ensure self participant failed meeting=%s contact=%s",
            meeting_id,
            self_contact_id,
            exc_info=True,
        )
        try:
            await db.rollback()
        except Exception:
            pass


def _behavioral_identity_empty(profile: Dict[str, Any]) -> bool:
    bi = profile.get("personal_behavioral_identity")
    if not isinstance(bi, dict):
        return True
    traits = bi.get("personality_traits") or []
    values = bi.get("values") or []
    style = _clean(bi.get("communication_style"))
    return not traits and not values and not style


async def enrich_self_twin_psychometrics(
    db: AsyncSession,
    user: User,
    *,
    meeting_id: Optional[str] = None,
    run_extraction: bool = False,
) -> bool:
    """
    Reuse the contact enrichment pipeline for the is_self_twin contact.

    - Always: refresh_contact_intel (human_factors, conversational fingerprint, …)
    - When run_extraction / empty behavioral identity: extract_contact_profile
    """
    area = get_personal_area_from_settings(user.settings)
    self_cid = _clean(area.get("self_contact_id"))
    if not self_cid:
        return False

    if meeting_id:
        await _ensure_self_meeting_participant(
            db, meeting_id=str(meeting_id), self_contact_id=self_cid
        )

    # Backfill participant rows for recent evidence meetings so intel has history.
    evidence = (area.get("snapshot") or {}).get("evidence_meeting_ids") or []
    if isinstance(evidence, list):
        for mid in list(evidence)[-12:]:
            if mid and str(mid) != str(meeting_id or ""):
                await _ensure_self_meeting_participant(
                    db, meeting_id=str(mid), self_contact_id=self_cid
                )

    try:
        from app.services.contact_intel_service import refresh_contact_intel

        await refresh_contact_intel(self_cid, db)
    except Exception:
        _log.warning("refresh_contact_intel failed for self twin %s", self_cid, exc_info=True)

    # Load current profile to decide on heavier extraction
    row = await db.execute(
        sa_text("SELECT first_name, last_name, profile_data FROM contacts WHERE id = :cid"),
        {"cid": self_cid},
    )
    cr = row.fetchone()
    if not cr:
        return False
    profile = cr[2] if isinstance(cr[2], dict) else {}
    if not isinstance(profile, dict):
        profile = {}

    need_extract = run_extraction or _behavioral_identity_empty(profile)
    # Cooldown: skip LLM extraction if recent (< 12h) unless profile still empty
    last_ext = _parse_iso(profile.get("last_ai_extraction"))
    if need_extract and last_ext and not _behavioral_identity_empty(profile):
        if datetime.now(timezone.utc) - last_ext < timedelta(hours=12):
            need_extract = False

    if not need_extract:
        return True

    try:
        from app.services.contact_osint_enrichment_service import fetch_contact_meetings_data
        from app.services.contact_extraction_service import extract_contact_profile

        contact_name = f"{cr[0] or ''} {cr[1] or ''}".strip() or (user.full_name or "Io")
        meetings_data = await fetch_contact_meetings_data(db, self_cid)
        if not meetings_data:
            return True
        extracted = await extract_contact_profile(
            contact_id=self_cid,
            contact_name=contact_name,
            meetings=meetings_data,
            existing_profile=profile,
        )
        if not isinstance(extracted, dict):
            return True
        # Preserve self twin flag + intel fields written by refresh_contact_intel
        merged = {**profile, **extracted, "is_self_twin": True}
        for key in (
            "human_factors",
            "conversational_fingerprint",
            "sentiment_distribution",
            "strategic_intelligence",
            "relationship_trend",
            "active_alerts",
            "relationship_map",
            "action_cards",
            "meeting_mentions",
            "discussed_contacts",
        ):
            if key in profile and (key not in extracted or _is_empty_psych(extracted.get(key))):
                merged[key] = profile[key]
        await db.execute(
            sa_text("UPDATE contacts SET profile_data = CAST(:data AS jsonb) WHERE id = :id"),
            {"data": json.dumps(merged), "id": self_cid},
        )
        await db.commit()
        return True
    except Exception:
        _log.warning("extract_contact_profile failed for self twin %s", self_cid, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
        return False


def _is_empty_psych(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str):
        return not val.strip()
    if isinstance(val, (list, dict)):
        return len(val) == 0
    return False


async def load_self_psychometric(db: AsyncSession, area: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Slice of self-contact profile_data + formal psychometric_profiles for Area Personale UI."""
    self_cid = _clean(area.get("self_contact_id"))
    if not self_cid:
        return None
    row = await db.execute(
        sa_text("SELECT profile_data FROM contacts WHERE id = :cid"),
        {"cid": self_cid},
    )
    cr = row.fetchone()
    if not cr:
        return None
    pd = cr[0] if isinstance(cr[0], dict) else {}
    if not isinstance(pd, dict):
        pd = {}

    profiles: List[Dict[str, Any]] = []
    try:
        pr = await db.execute(
            sa_text(
                "SELECT id, profile_type, analysis_text, source, confidence_level "
                "FROM psychometric_profiles WHERE contact_id = :cid "
                "ORDER BY created_at DESC NULLS LAST LIMIT 8"
            ),
            {"cid": self_cid},
        )
        for r in pr.fetchall():
            profiles.append(
                {
                    "id": str(r[0]) if r[0] else None,
                    "profile_type": r[1],
                    "analysis_text": r[2],
                    "source": r[3],
                    "confidence_level": r[4],
                }
            )
    except Exception:
        _log.debug("load psychometric_profiles for self failed", exc_info=True)

    return {
        "human_factors": pd.get("human_factors") if isinstance(pd.get("human_factors"), dict) else None,
        "conversational_fingerprint": pd.get("conversational_fingerprint")
        if isinstance(pd.get("conversational_fingerprint"), dict)
        else None,
        "personal_behavioral_identity": pd.get("personal_behavioral_identity")
        if isinstance(pd.get("personal_behavioral_identity"), dict)
        else None,
        "emotions_wellbeing": pd.get("emotions_wellbeing")
        if isinstance(pd.get("emotions_wellbeing"), dict)
        else None,
        "motivations_goals": pd.get("motivations_goals")
        if isinstance(pd.get("motivations_goals"), dict)
        else None,
        "psychometric_profiles": profiles,
        "extraction_confidence": pd.get("extraction_confidence"),
        "last_ai_extraction": pd.get("last_ai_extraction"),
    }
