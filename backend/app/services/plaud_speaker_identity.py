"""
Cross-meeting speaker identity via Plaud labels + embeddings stored on contacts.

Plaud Note links people by:
  - Renamed speaker labels (e.g. "Alberto Ravagni CEO Net zero hub")
  - original_speaker ("Speaker 2") when a rename exists
  - embeddingKey (stable voice fingerprint id per speaker in a file)
  - optional embedding vectors (Embedded ASR / some exports)

We mirror that: fuzzy name match → embeddingKey/voice match → auto-create named
contacts (with role/company labels) so business users never need daily manual linking.

First-name-only mentions never randomly pick among homonyms: deterministic signals
first (unique first name, full name, email, strong co-occurrence), then AI compares
current recording context vs each candidate's prior meetings and abstains below
PLAUD_FIRST_NAME_DISAMBIG_THRESHOLD (provisional contact instead of wrong merge).
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from typing import Any, Dict, List, Optional, Set, Tuple
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.models.contact import Contact
from app.models.meeting import Meeting, MeetingParticipant
from app.services.ai_usage import openrouter_usage_payload, record_openrouter_usage

logger = logging.getLogger(__name__)

PROFILE_VOICE_KEY = "plaud_voice"
PROFILE_PLAUD_IDENTITY_KEY = "plaud_identity"

_GENERIC_SPEAKER_RE = re.compile(r"^speaker\s*\d+$", re.IGNORECASE)

# Self-introduction / address patterns (IT + EN) — capture person-like names
_SELF_INTRO_RE = re.compile(
    r"(?i)\b(?:mi chiamo|io sono|sono|this is|i(?:'m| am)|my name is|chiamo)\s+"
    r"([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{1,}(?:\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{1,}){0,2})"
)
_ADDRESS_RE = re.compile(
    r"(?i)\b(?:ciao|salve|buongiorno|buonasera|grazie|senti|ascolta|caro|cara|dear|hi|hey)\s+"
    r"([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{1,}(?:\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{1,}){0,2})\b"
)
_CAPITALIZED_NAME_RE = re.compile(
    r"\b([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{2,}(?:\s+[A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ]{2,}){1,2})\b"
)
_NAME_STOPWORDS = {
    "ciao",
    "grazie",
    "perfetto",
    "ok",
    "okay",
    "allora",
    "benissimo",
    "esatto",
    "speaker",
    "italia",
    "europe",
    "europa",
    "meeting",
    "riunione",
    "project",
    "progetto",
    "company",
    "azienda",
    "società",
    "societa",
    "google",
    "microsoft",
    "saudi",
    "arabia",
    "padova",
    "trentino",
    "bolzano",
    "fincantieri",
    "solidera",
    "netzero",
    "net zero",
    # Italian / EN function words — reject capitalized phrase false positives
    "di",
    "da",
    "del",
    "della",
    "delle",
    "dei",
    "degli",
    "lo",
    "la",
    "le",
    "gli",
    "un",
    "una",
    "uno",
    "per",
    "con",
    "non",
    "anche",
    "come",
    "che",
    "chi",
    "cosa",
    "cose",
    "tante",
    "molto",
    "molti",
    "quelli",
    "quelle",
    "questo",
    "questa",
    "questi",
    "queste",
    "loro",
    "noi",
    "voi",
    "due",
    "tre",
    "milioni",
    "mercato",
    "settore",
    "separate",
    "separati",
    "aspetti",
    "piazza",
    "inseriti",
    "procedure",
    "gestione",
    "sicurezza",
    "piano",
    "comunicazione",
    "tematiche",
    "prioritarie",
    "collaborazioni",
    "iniziative",
    "strategiche",
    "the",
    "and",
    "for",
    "with",
    "from",
    "this",
    "that",
    "these",
    "those",
}

# Tokens that usually start a role/org suffix after a person name
_ROLE_HINTS = {
    "ceo",
    "cto",
    "cfo",
    "coo",
    "founder",
    "cofounder",
    "co-founder",
    "president",
    "presidente",
    "director",
    "direttore",
    "direttrice",
    "manager",
    "ing",
    "ing.",
    "avv",
    "avv.",
    "dott",
    "dott.",
    "dr",
    "dr.",
    "prof",
    "prof.",
    "on",
    "on.",
    "sig",
    "sig.",
    "partner",
    "head",
    "lead",
    "vp",
    "svp",
}


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return -1.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        fx = float(x)
        fy = float(y)
        dot += fx * fy
        na += fx * fx
        nb += fy * fy
    if na <= 0 or nb <= 0:
        return -1.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def _norm_name(value: str) -> str:
    return " ".join((value or "").strip().lower().split())


def is_generic_speaker_label(label: str) -> bool:
    return bool(_GENERIC_SPEAKER_RE.match(_norm_name(label)))


def parse_plaud_speaker_label(label: str) -> Dict[str, Any]:
    """
    Split a Plaud renamed speaker into person name + role/org suffix.
    "Alberto Ravagni CEO Net zero hub" → name Alberto Ravagni, role CEO Net zero hub
    """
    raw = (label or "").strip()
    key = _norm_name(raw)
    if not raw or is_generic_speaker_label(raw):
        return {
            "raw_label": raw,
            "is_generic": True,
            "person_name": "",
            "first_name": "",
            "last_name": "",
            "role_org": "",
            "name_key": key,
        }

    tokens = raw.split()
    split_at: Optional[int] = None
    # Prefer splitting when a role hint appears after at least 2 name tokens
    for i, tok in enumerate(tokens):
        t = tok.lower().rstrip(".,;")
        if i >= 2 and t in _ROLE_HINTS:
            split_at = i
            break
    # Heuristic: if 4+ tokens and no role hint, keep first 2 as name (First Last)
    if split_at is None and len(tokens) >= 4:
        # Only auto-split when later tokens look like org (capitalized multi-word) —
        # keep first two as name.
        split_at = 2

    if split_at is not None and split_at >= 2:
        name_tokens = tokens[:split_at]
        role_tokens = tokens[split_at:]
    else:
        name_tokens = tokens
        role_tokens = []

    person_name = " ".join(name_tokens).strip()
    role_org = " ".join(role_tokens).strip()
    first = name_tokens[0] if name_tokens else ""
    last = " ".join(name_tokens[1:]) if len(name_tokens) > 1 else ""
    return {
        "raw_label": raw,
        "is_generic": False,
        "person_name": person_name,
        "first_name": first,
        "last_name": last,
        "role_org": role_org,
        "name_key": _norm_name(person_name),
    }


def _contact_voice_blob(contact: Contact) -> Dict[str, Any]:
    pd = contact.profile_data if isinstance(contact.profile_data, dict) else {}
    voice = pd.get(PROFILE_VOICE_KEY)
    return voice if isinstance(voice, dict) else {}


def _contact_plaud_identity(contact: Contact) -> Dict[str, Any]:
    pd = contact.profile_data if isinstance(contact.profile_data, dict) else {}
    ident = pd.get(PROFILE_PLAUD_IDENTITY_KEY)
    return ident if isinstance(ident, dict) else {}


def get_contact_embedding(contact: Contact) -> Optional[List[float]]:
    voice = _contact_voice_blob(contact)
    emb = voice.get("embedding")
    if isinstance(emb, list) and emb and all(isinstance(x, (int, float)) for x in emb):
        return [float(x) for x in emb]
    return None


def get_contact_voice_id(contact: Contact) -> Optional[str]:
    voice = _contact_voice_blob(contact)
    vid = voice.get("voice_id") or voice.get("speaker_id") or voice.get("embedding_key")
    if vid is not None and str(vid).strip():
        return str(vid).strip()
    return None


def collect_speaker_labels(diarized: Optional[Dict[str, Any]]) -> Set[str]:
    labels: Set[str] = set()
    if not isinstance(diarized, dict):
        return labels
    for u in diarized.get("utterances") or []:
        if not isinstance(u, dict):
            continue
        label = str(u.get("speaker_label") or u.get("speaker") or "").strip()
        if label:
            labels.add(label)
    for sp in diarized.get("speakers") or []:
        if isinstance(sp, dict):
            label = str(sp.get("label") or sp.get("speaker_label") or sp.get("name") or "").strip()
        else:
            label = str(sp or "").strip()
        if label:
            labels.add(label)
    return labels


def collect_dialog_speaker_labels(diarized: Optional[Dict[str, Any]]) -> List[str]:
    """Dialog speaker labels only (excludes synthetic __mention__* participant keys)."""
    return sorted(
        l for l in collect_speaker_labels(diarized) if l and not str(l).startswith("__")
    )


def _label_matches_user_name(label: str, user_full_name: Optional[str]) -> bool:
    uname = _norm_name(user_full_name or "")
    if not uname or len(uname) < 3:
        return False
    if is_generic_speaker_label(label):
        return False
    parsed = parse_plaud_speaker_label(label)
    name_key = parsed.get("name_key") or _norm_name(label)
    if not name_key:
        return False
    return uname in name_key or name_key in uname


def apply_self_name_to_speaker_map(
    *,
    diarized: Optional[Dict[str, Any]],
    speaker_map: Optional[Dict[str, Any]],
    self_contact_id: Optional[str],
    user_full_name: Optional[str],
) -> Dict[str, str]:
    """Map dialog speakers whose label/name matches the account user to the self twin."""
    out: Dict[str, str] = {
        str(k): str(v)
        for k, v in (speaker_map or {}).items()
        if k and v and not str(k).startswith("__")
    }
    self_cid = str(self_contact_id).strip() if self_contact_id else ""
    if not self_cid:
        return out
    for label in collect_dialog_speaker_labels(diarized):
        if _label_matches_user_name(label, user_full_name):
            out[label] = self_cid
    return out


def is_solo_or_self_only_meeting(
    *,
    diarized: Optional[Dict[str, Any]] = None,
    speaker_contact_map: Optional[Dict[str, Any]] = None,
    self_contact_id: Optional[str] = None,
    user_full_name: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Detect personal solo / self-only notes (only the user speaking).

    True when:
      - 0–1 dialog speakers (Speaker 1 only, or empty/untitled memo)
      - every dialog speaker label is the user's name (or generic + that name)
      - every mapped dialog speaker resolves to self_contact_id
    """
    labels = collect_dialog_speaker_labels(diarized)
    smap = {
        str(k): str(v)
        for k, v in (speaker_contact_map or {}).items()
        if v and str(k).strip() and not str(k).startswith("__")
    }
    self_cid = str(self_contact_id).strip() if self_contact_id else ""

    if not labels:
        return True, "no_speakers"

    if len(labels) == 1:
        label = labels[0]
        if self_cid and smap.get(label) and smap[label] != self_cid:
            # Explicitly mapped to someone else — external mono meeting.
            return False, ""
        if self_cid and smap.get(label) == self_cid:
            return True, "single_speaker_self"
        if is_generic_speaker_label(label):
            # Typical Plaud voice-memo: only "Speaker 1".
            return True, "single_generic_speaker"
        if _label_matches_user_name(label, user_full_name):
            return True, "single_named_self"
        # Single renamed speaker who is not the user → treat as external (import+contacts).
        return False, ""

    if self_cid:
        mapped = {smap[l] for l in labels if smap.get(l)}
        if mapped == {self_cid} and all(smap.get(l) == self_cid for l in labels):
            return True, "all_speakers_self"

    named = [l for l in labels if not is_generic_speaker_label(l)]
    generics = [l for l in labels if is_generic_speaker_label(l)]
    if named and all(_label_matches_user_name(l, user_full_name) for l in named):
        # e.g. "Luca Rossi" + optional generic track from diarization noise
        if len(generics) <= 1:
            return True, "named_self_only"

    return False, ""


def apply_solo_self_speaker_map(
    *,
    diarized: Optional[Dict[str, Any]],
    self_contact_id: Optional[str],
    existing_map: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """
    For solo/self-only notes: map dialog speakers to the self twin contact.
    Drops synthetic __mention__ keys so mentioned third parties are not participants.
    """
    labels = collect_dialog_speaker_labels(diarized)
    self_cid = str(self_contact_id).strip() if self_contact_id else ""
    out: Dict[str, str] = {}
    if self_cid:
        for label in labels:
            out[label] = self_cid
        return out
    # No self twin linked yet — keep prior dialog mappings only (no mention keys).
    for label in labels:
        raw = (existing_map or {}).get(label)
        if raw:
            out[label] = str(raw)
    return out


def collect_speaker_meta(diarized: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    Per speaker_label: original_speaker, embedding_key, embedding (if any).
    """
    meta: Dict[str, Dict[str, Any]] = {}
    if not isinstance(diarized, dict):
        return meta

    emb_map = diarized.get("speaker_embeddings") if isinstance(diarized.get("speaker_embeddings"), dict) else {}
    key_map = diarized.get("speaker_embedding_keys") if isinstance(diarized.get("speaker_embedding_keys"), dict) else {}

    for label in collect_speaker_labels(diarized):
        meta[label] = {
            "original_speaker": None,
            "embedding_key": key_map.get(label),
            "embedding": emb_map.get(label) if isinstance(emb_map.get(label), list) else None,
        }

    for u in diarized.get("utterances") or []:
        if not isinstance(u, dict):
            continue
        label = str(u.get("speaker_label") or "").strip()
        if not label:
            continue
        slot = meta.setdefault(
            label,
            {"original_speaker": None, "embedding_key": None, "embedding": None},
        )
        if u.get("original_speaker") and not slot.get("original_speaker"):
            slot["original_speaker"] = str(u["original_speaker"]).strip()
        if u.get("embedding_key") and not slot.get("embedding_key"):
            slot["embedding_key"] = str(u["embedding_key"]).strip()
        emb = u.get("embedding")
        if isinstance(emb, list) and emb and not slot.get("embedding"):
            slot["embedding"] = [float(x) for x in emb if isinstance(x, (int, float))]

    return meta


async def match_speakers_to_contacts(
    db: AsyncSession,
    *,
    diarized: Dict[str, Any],
    candidate_contact_ids: Optional[List[UUID]] = None,
    created_by: Optional[UUID] = None,
) -> Dict[str, str]:
    """Auto-map speaker_label → contact_id using embeddingKey and/or embedding vectors."""
    speaker_meta = collect_speaker_meta(diarized)
    embeddings = diarized.get("speaker_embeddings") if isinstance(diarized, dict) else None
    if not isinstance(embeddings, dict):
        embeddings = {}

    q = select(Contact)
    if candidate_contact_ids:
        q = q.where(Contact.id.in_(candidate_contact_ids))
    elif created_by is not None:
        q = q.where(Contact.created_by == created_by)
    contacts = list((await db.execute(q)).scalars().all())
    if not contacts:
        return {}

    # Index by embedding_key / voice_id
    by_key: Dict[str, Contact] = {}
    contact_embs: List[Tuple[Contact, List[float]]] = []
    for c in contacts:
        vid = get_contact_voice_id(c)
        if vid:
            by_key[vid] = c
        emb = get_contact_embedding(c)
        if emb:
            contact_embs.append((c, emb))

    used_contacts: Set[str] = set()
    mapping: Dict[str, str] = {}
    threshold = float(settings.PLAUD_SPEAKER_MATCH_THRESHOLD)

    for label, meta in speaker_meta.items():
        ek = meta.get("embedding_key")
        if ek and ek in by_key:
            c = by_key[ek]
            cid = str(c.id)
            if cid not in used_contacts:
                mapping[str(label)] = cid
                used_contacts.add(cid)
                continue

        emb_raw = embeddings.get(label) or meta.get("embedding")
        if not isinstance(emb_raw, list) or not contact_embs:
            continue
        emb = [float(x) for x in emb_raw if isinstance(x, (int, float))]
        if not emb:
            continue
        best: Optional[Tuple[float, Contact]] = None
        for c, c_emb in contact_embs:
            cid = str(c.id)
            if cid in used_contacts:
                continue
            score = _cosine_similarity(emb, c_emb)
            if score < threshold:
                continue
            if best is None or score > best[0]:
                best = (score, c)
        if best is None:
            continue
        score, contact = best
        mapping[str(label)] = str(contact.id)
        used_contacts.add(str(contact.id))
        logger.info(
            "Plaud auto-matched %s → %s %s (score=%.3f)",
            label,
            contact.first_name,
            contact.last_name,
            score,
        )
    return mapping


def match_speakers_by_name(
    diarized: Dict[str, Any],
    name_to_contact_id: Dict[str, str],
) -> Dict[str, str]:
    """
    Map Plaud renamed speakers onto contacts by normalized display name.
    Handles "Name + role/company" labels via prefix / containment of multi-token names.

    First-name-only labels never match via substring against longer contact names
    (that would randomly collide among many "Alberto" contacts). Unique first-name
    index entries (built only when count==1) remain allowed via exact key lookup.
    """
    if not name_to_contact_id:
        return {}
    labels = collect_speaker_labels(diarized)
    # Prefer longer contact names to avoid first-name-only collisions.
    contact_names = sorted(
        (n for n in name_to_contact_id.keys() if n and " " in n),
        key=len,
        reverse=True,
    )
    out: Dict[str, str] = {}
    used: Set[str] = set()

    for label in labels:
        parsed = parse_plaud_speaker_label(label)
        if parsed["is_generic"]:
            continue
        name_key = parsed["name_key"]
        tokens = name_key.split()
        first_name_only = len(tokens) == 1
        candidates = []
        for key in filter(None, [name_key, _norm_name(label)]):
            if key in name_to_contact_id:
                # Exact index hit — unique first names are indexed; ambiguous are not.
                candidates.append((len(key), key))
        if not first_name_only:
            for n in range(len(tokens), 1, -1):
                prefix = " ".join(tokens[:n])
                if prefix in name_to_contact_id:
                    candidates.append((len(prefix), prefix))
            for cname in contact_names:
                # Multi-token label may contain or be contained by a contact full name.
                if cname in name_key or name_key in cname or cname in _norm_name(label):
                    candidates.append((len(cname), cname))

        candidates.sort(key=lambda x: x[0], reverse=True)
        for _, key in candidates:
            cid = name_to_contact_id[key]
            if cid in used:
                continue
            out[label] = cid
            used.add(cid)
            break
    return out


def build_name_index(contacts: List[Contact]) -> Dict[str, str]:
    """
    Map normalized names → contact id.
    Includes full name, and Plaud identity person_name / raw_label (not bare first/last alone
    unless unique) to reduce collisions among many "Alberto" contacts.
    """
    idx: Dict[str, str] = {}
    first_counts: Dict[str, int] = {}
    last_counts: Dict[str, int] = {}
    for c in contacts:
        first = _norm_name(c.first_name or "")
        last = _norm_name(c.last_name or "")
        if first:
            first_counts[first] = first_counts.get(first, 0) + 1
        if last:
            last_counts[last] = last_counts.get(last, 0) + 1

    for c in contacts:
        full = _norm_name(f"{c.first_name or ''} {c.last_name or ''}")
        if full:
            idx[full] = str(c.id)
        first = _norm_name(c.first_name or "")
        last = _norm_name(c.last_name or "")
        # Only index unique first/last to avoid wrong collisions
        if first and first_counts.get(first) == 1 and first not in idx:
            idx[first] = str(c.id)
        if last and last_counts.get(last) == 1 and last not in idx:
            idx[last] = str(c.id)

        ident = _contact_plaud_identity(c)
        for key in ("person_name", "raw_label", "name_key"):
            val = _norm_name(str(ident.get(key) or ""))
            if val and " " in val:
                idx[val] = str(c.id)
        role = _norm_name(str(ident.get("role_org") or ""))
        if full and role:
            idx[_norm_name(f"{full} {role}")] = str(c.id)
    return idx


def merge_speaker_maps(
    base: Optional[Dict[str, Any]],
    auto: Optional[Dict[str, str]],
) -> Dict[str, Any]:
    out: Dict[str, Any] = dict(base or {})
    for k, v in (auto or {}).items():
        if k not in out or not out.get(k):
            out[k] = v
    return out


async def _create_contact_from_plaud_speaker(
    db: AsyncSession,
    *,
    user_id: UUID,
    label: str,
    meta: Dict[str, Any],
) -> Contact:
    parsed = parse_plaud_speaker_label(label)
    first = (parsed["first_name"] or label)[:255]
    last = (parsed["last_name"] or "")[:255]
    contact = Contact(
        first_name=first,
        last_name=last or None,
        created_by=user_id,
        enrichment_status="pending",
        confidence_level="low",
        notes=f"Auto-creato da Plaud ({label})"[:2000],
    )
    pd: Dict[str, Any] = {
        PROFILE_PLAUD_IDENTITY_KEY: {
            "raw_label": parsed["raw_label"],
            "person_name": parsed["person_name"],
            "name_key": parsed["name_key"],
            "role_org": parsed["role_org"],
            "original_speaker": meta.get("original_speaker"),
            "embedding_key": meta.get("embedding_key"),
            "source": "plaud_auto_create",
        },
        PROFILE_VOICE_KEY: {
            "voice_id": label,
            "embedding_key": meta.get("embedding_key"),
            "source": "plaud",
        },
    }
    emb = meta.get("embedding")
    if isinstance(emb, list) and emb:
        pd[PROFILE_VOICE_KEY]["embedding"] = [float(x) for x in emb if isinstance(x, (int, float))]
        pd[PROFILE_VOICE_KEY]["embedding_dim"] = len(pd[PROFILE_VOICE_KEY]["embedding"])
    contact.profile_data = pd
    db.add(contact)
    await db.flush()
    logger.info(
        "Plaud auto-created contact %s (%s %s) from label=%r role=%r",
        contact.id,
        first,
        last,
        label,
        parsed["role_org"],
    )
    return contact


def _looks_like_person_name(name: str) -> bool:
    key = _norm_name(name)
    if not key or key in _NAME_STOPWORDS:
        return False
    parts = key.split()
    if len(parts) < 1 or len(parts) > 3:
        return False
    if any(p in _NAME_STOPWORDS for p in parts):
        return False
    # Reject all-caps acronyms / short tokens
    raw_parts = (name or "").split()
    if any(len(p) <= 2 and p.isupper() for p in raw_parts):
        return False
    if len(parts) == 1 and len(parts[0]) < 3:
        return False
    # Multi-token: each token should look name-like (letters only, not digits)
    if any(any(ch.isdigit() for ch in p) for p in parts):
        return False
    return True


def extract_person_names_from_text(text: str) -> List[str]:
    """Heuristic person-name extraction from a transcript snippet."""
    if not (text or "").strip():
        return []
    found: List[str] = []
    seen: Set[str] = set()

    def add(raw: str) -> None:
        name = " ".join((raw or "").strip().split())
        # Trim trailing punctuation
        name = name.rstrip(".,;:!?")
        if not _looks_like_person_name(name):
            return
        key = _norm_name(name)
        if key in seen:
            return
        seen.add(key)
        found.append(name)

    for rx in (_SELF_INTRO_RE, _ADDRESS_RE):
        for m in rx.finditer(text):
            add(m.group(1))
    for m in _CAPITALIZED_NAME_RE.finditer(text):
        add(m.group(1))
    return found


def extract_speaker_mention_hints(
    diarized: Optional[Dict[str, Any]],
    *,
    extra_text: Optional[str] = None,
) -> Dict[str, List[str]]:
    """
    For each speaker label, collect person names hinted by:
      - self-intro in their own turns
      - names addressed in others' turns (weaker)
    Plus global names from plain_text / summary.
    """
    hints: Dict[str, List[str]] = {}
    if not isinstance(diarized, dict):
        diarized = {}

    utterances = diarized.get("utterances") if isinstance(diarized.get("utterances"), list) else []
    by_speaker_text: Dict[str, List[str]] = {}
    for u in utterances:
        if not isinstance(u, dict):
            continue
        label = str(u.get("speaker_label") or u.get("speaker") or "").strip()
        text = str(u.get("text") or u.get("content") or "").strip()
        if not label or not text:
            continue
        by_speaker_text.setdefault(label, []).append(text)

    # Self-intro / address inside own turns (strong)
    for label, texts in by_speaker_text.items():
        blob = " ".join(texts)
        names: List[str] = []
        for m in _SELF_INTRO_RE.finditer(blob):
            n = m.group(1).strip()
            if _looks_like_person_name(n):
                names.append(n)
        for m in _ADDRESS_RE.finditer(blob):
            n = m.group(1).strip()
            # Addressing usually names the *other* person — still useful globally
            if _looks_like_person_name(n):
                names.append(n)
        if names:
            # Prefer self-intro order
            dedup: List[str] = []
            seen: Set[str] = set()
            for n in names:
                k = _norm_name(n)
                if k not in seen:
                    seen.add(k)
                    dedup.append(n)
            hints[label] = dedup

    global_names = extract_person_names_from_text(str(diarized.get("plain_text") or ""))
    if extra_text:
        global_names.extend(extract_person_names_from_text(extra_text))
    # Participants line in Plaud notes: "> Partecipanti: A, B"
    if extra_text:
        for m in re.finditer(
            r"(?i)partecipanti?\s*:\s*([^\n]+)",
            extra_text,
        ):
            for part in re.split(r"[,;/]| e | and ", m.group(1)):
                n = part.strip().strip("-•*")
                if _looks_like_person_name(n):
                    global_names.append(n)

    # Dedup globals
    g_seen: Set[str] = set()
    globals_unique: List[str] = []
    for n in global_names:
        k = _norm_name(n)
        if k not in g_seen and _looks_like_person_name(n):
            g_seen.add(k)
            globals_unique.append(n)
    hints["__global__"] = globals_unique
    return hints


def _token_count(name: str) -> int:
    return len([t for t in _norm_name(name).split() if t])


def _is_first_name_only(name: str) -> bool:
    return _token_count(name) == 1


def contacts_sharing_first_name(contacts: List[Contact], first_name: str) -> List[Contact]:
    key = _norm_name(first_name)
    if not key:
        return []
    return [c for c in contacts if _norm_name(c.first_name or "") == key]


def build_recording_context(
    *,
    diarized: Optional[Dict[str, Any]] = None,
    extra_text: Optional[str] = None,
    meeting_title: Optional[str] = None,
    speaker_map: Optional[Dict[str, str]] = None,
    contacts: Optional[List[Contact]] = None,
) -> Dict[str, Any]:
    """Compact context blob for first-name AI disambiguation."""
    diarized = diarized if isinstance(diarized, dict) else {}
    plain = str(diarized.get("plain_text") or "")[:4000]
    summary = (extra_text or "")[:4000]
    other_participants: List[str] = []
    if speaker_map and contacts:
        by_id = {str(c.id): c for c in contacts}
        for cid in speaker_map.values():
            c = by_id.get(str(cid))
            if not c:
                continue
            other_participants.append(
                f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip()
            )
    org_cues: List[str] = []
    blob = f"{meeting_title or ''}\n{summary}\n{plain}"
    for m in re.finditer(
        r"(?i)\b(?:azienda|company|società|hub|srl|spa|gmbh|inc\.?|ltd\.?)\s+[A-ZÀ-ÖØ-Þ][\wÀ-öØ-öø-ÿ&.' -]{1,40}",
        blob,
    ):
        org_cues.append(m.group(0).strip())
    return {
        "title": (meeting_title or "")[:255],
        "summary": summary[:2500],
        "transcript_excerpt": plain[:2500],
        "other_participants": sorted(set(p for p in other_participants if p))[:20],
        "org_cues": org_cues[:15],
    }


def _contact_org_cues(contact: Contact) -> List[str]:
    cues: List[str] = []
    ident = _contact_plaud_identity(contact)
    if ident.get("role_org"):
        cues.append(str(ident["role_org"]))
    pd = contact.profile_data if isinstance(contact.profile_data, dict) else {}
    for key in ("company", "organization", "org", "employer"):
        val = pd.get(key)
        if isinstance(val, str) and val.strip():
            cues.append(val.strip())
    if contact.notes:
        cues.append(str(contact.notes)[:200])
    if contact.email:
        domain = str(contact.email).split("@")[-1].strip().lower()
        if domain and domain not in {"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "icloud.com"}:
            cues.append(domain)
    return cues[:10]


async def _prior_meetings_for_contact(
    db: AsyncSession,
    *,
    contact_id: UUID,
    user_id: UUID,
    limit: int = 5,
) -> List[Dict[str, Any]]:
    rows = (
        await db.execute(
            select(Meeting)
            .join(MeetingParticipant, MeetingParticipant.meeting_id == Meeting.id)
            .where(
                MeetingParticipant.contact_id == contact_id,
                Meeting.created_by == user_id,
            )
            .order_by(Meeting.start_time.desc())
            .limit(limit)
        )
    ).scalars().all()
    out: List[Dict[str, Any]] = []
    for m in rows:
        co_names: List[str] = []
        parts = (
            await db.execute(
                select(Contact)
                .join(MeetingParticipant, MeetingParticipant.contact_id == Contact.id)
                .where(
                    MeetingParticipant.meeting_id == m.id,
                    Contact.id != contact_id,
                )
                .limit(12)
            )
        ).scalars().all()
        for c in parts:
            co_names.append(f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip())
        out.append(
            {
                "title": (m.title or "")[:200],
                "main_topic": (m.main_topic or "")[:200],
                "summary": ((m.ai_summary or m.transcription_summary or "")[:600]),
                "co_participants": [n for n in co_names if n],
            }
        )
    return out


def _deterministic_first_name_pick(
    *,
    first_name: str,
    candidates: List[Contact],
    recording_ctx: Dict[str, Any],
) -> Optional[Contact]:
    """
    High-precision non-AI signals only. Never pick among equal candidates.
    Returns a contact only when exactly one candidate wins a strong signal.
    """
    if len(candidates) == 1:
        return candidates[0]
    blob = " ".join(
        [
            str(recording_ctx.get("title") or ""),
            str(recording_ctx.get("summary") or ""),
            str(recording_ctx.get("transcript_excerpt") or ""),
            " ".join(recording_ctx.get("org_cues") or []),
            " ".join(recording_ctx.get("other_participants") or []),
        ]
    ).lower()

    # Email / surname literal in recording
    surname_hits: List[Contact] = []
    email_hits: List[Contact] = []
    for c in candidates:
        last = _norm_name(c.last_name or "")
        if last and len(last) >= 3 and last in blob:
            surname_hits.append(c)
        email = (c.email or "").strip().lower()
        if email and email in blob:
            email_hits.append(c)
    if len(email_hits) == 1:
        return email_hits[0]
    if len(surname_hits) == 1:
        return surname_hits[0]

    # Org cue overlap with contact role/company
    org_hits: List[Contact] = []
    for c in candidates:
        cues = [_norm_name(x) for x in _contact_org_cues(c) if x]
        if any(cue and len(cue) >= 4 and cue in blob for cue in cues):
            org_hits.append(c)
    if len(org_hits) == 1:
        return org_hits[0]

    # Strong co-occurrence: candidate previously met with 2+ current other participants
    others = {_norm_name(x) for x in (recording_ctx.get("other_participants") or []) if x}
    # Cannot compute prior meetings synchronously here — skip; AI path loads history.
    _ = (first_name, others)
    return None


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else None
    except Exception:
        pass
    m = re.search(r"\{[\s\S]*\}", raw)
    if not m:
        return None
    try:
        val = json.loads(m.group(0))
        return val if isinstance(val, dict) else None
    except Exception:
        return None


async def _ai_disambiguate_first_name(
    *,
    first_name: str,
    recording_ctx: Dict[str, Any],
    candidates_payload: List[Dict[str, Any]],
    user_id: Optional[UUID] = None,
) -> Tuple[Optional[str], float, str]:
    """
    Ask OpenRouter which candidate matches. Returns (contact_id|None, confidence, reason).
    Abstains (None) on API failure or low confidence.
    """
    if not bool(getattr(settings, "MEETING_ANALYSIS_ENABLE_AI", True)):
        return None, 0.0, "ai_disabled"
    api_key = (getattr(settings, "OPENROUTER_API_KEY", "") or "").strip()
    if not api_key:
        return None, 0.0, "no_api_key"

    threshold = float(getattr(settings, "PLAUD_FIRST_NAME_DISAMBIG_THRESHOLD", 0.78))
    models_raw = (getattr(settings, "OPENROUTER_MODEL_CANDIDATES", "") or "").strip()
    models = [m.strip() for m in models_raw.split(",") if m.strip()] or [
        "mistralai/mistral-7b-instruct:free",
        "meta-llama/llama-3.1-8b-instruct:free",
    ]
    base = (getattr(settings, "OPENROUTER_BASE_URL", "") or "https://openrouter.ai/api/v1").rstrip("/")
    timeout = min(60, max(20, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140))))

    system = (
        "You disambiguate people who share a first name. "
        "Return ONLY a JSON object. Never guess: if unsure, abstain."
    )
    prompt = {
        "task": "pick_contact_or_abstain",
        "first_name_mentioned": first_name,
        "current_recording": recording_ctx,
        "candidates": candidates_payload,
        "instructions": [
            "Compare current recording context with each candidate's prior meetings and org cues.",
            "Prefer unique overlaps: surnames, companies, co-participants, topics.",
            f"If confidence < {threshold}, set contact_id to null.",
            "Never pick randomly among equally plausible candidates.",
        ],
        "response_schema": {
            "contact_id": "string UUID of chosen candidate or null",
            "confidence": "number 0..1",
            "reason": "short string",
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = (getattr(settings, "OPENROUTER_SITE_URL", "") or "").strip()
    app_name = (getattr(settings, "OPENROUTER_APP_NAME", "") or "").strip() or "OSINT Plaud Speaker ID"
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    last_err = None
    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)},
                ],
                "temperature": 0.05,
                **openrouter_usage_payload(),
            }
            try:
                t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json=payload)
                if r.status_code >= 400:
                    last_err = f"{model} status={r.status_code}"
                    continue
                body = r.json()
                choices = body.get("choices") or []
                if not choices:
                    last_err = f"{model} no choices"
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage") if isinstance(body.get("usage"), dict) else {},
                    module="plaud_speaker_disambiguation",
                    user_id=user_id,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                )
                content = choices[0].get("message", {}).get("content", "")
                if isinstance(content, list):
                    content = "\n".join(
                        str(p.get("text") or "")
                        for p in content
                        if isinstance(p, dict)
                    )
                parsed = _extract_json_object(str(content))
                if not parsed:
                    last_err = f"{model} non-json"
                    continue
                cid_raw = parsed.get("contact_id")
                try:
                    conf = float(parsed.get("confidence") or 0.0)
                except (TypeError, ValueError):
                    conf = 0.0
                reason = str(parsed.get("reason") or "")[:300]
                valid_ids = {str(c["contact_id"]) for c in candidates_payload}
                if cid_raw is None or str(cid_raw).lower() in {"null", "none", ""}:
                    return None, conf, reason or "abstain"
                cid = str(cid_raw)
                if cid not in valid_ids:
                    return None, 0.0, "invalid_contact_id"
                if conf < threshold:
                    return None, conf, reason or "below_threshold"
                return cid, conf, reason
            except Exception as e:
                last_err = f"{model}: {e}"
                logger.warning("Plaud first-name AI disambiguation failed: %s", last_err)
                continue
    logger.warning("Plaud first-name AI unavailable: %s", last_err)
    return None, 0.0, last_err or "ai_failed"


async def _resolve_first_name_among_candidates(
    db: AsyncSession,
    *,
    user_id: UUID,
    first_name: str,
    candidates: List[Contact],
    recording_ctx: Dict[str, Any],
) -> Tuple[Optional[Contact], Dict[str, Any]]:
    """Deterministic signals first, then AI. Never random."""
    meta: Dict[str, Any] = {"first_name": first_name, "candidate_count": len(candidates)}
    if not candidates:
        return None, {**meta, "method": "none"}
    if len(candidates) == 1:
        return candidates[0], {**meta, "method": "unique_first_name", "confidence": 1.0}

    det = _deterministic_first_name_pick(
        first_name=first_name,
        candidates=candidates,
        recording_ctx=recording_ctx,
    )
    if det is not None:
        return det, {
            **meta,
            "method": "deterministic",
            "confidence": 1.0,
            "contact_id": str(det.id),
        }

    # Enrich with prior meetings + co-occurrence for AI
    payloads: List[Dict[str, Any]] = []
    current_others = {_norm_name(x) for x in (recording_ctx.get("other_participants") or [])}
    strong_co: List[Contact] = []
    for c in candidates:
        history = await _prior_meetings_for_contact(db, contact_id=c.id, user_id=user_id, limit=5)
        prior_cos: Set[str] = set()
        for h in history:
            for n in h.get("co_participants") or []:
                prior_cos.add(_norm_name(n))
        overlap = sorted(current_others & prior_cos)
        if len(overlap) >= 2:
            strong_co.append(c)
        payloads.append(
            {
                "contact_id": str(c.id),
                "full_name": f"{(c.first_name or '').strip()} {(c.last_name or '').strip()}".strip(),
                "email": c.email,
                "org_cues": _contact_org_cues(c),
                "prior_meetings": history,
                "co_participant_overlap": overlap,
            }
        )
    if len(strong_co) == 1:
        return strong_co[0], {
            **meta,
            "method": "co_occurrence",
            "confidence": 0.95,
            "contact_id": str(strong_co[0].id),
        }

    cid, conf, reason = await _ai_disambiguate_first_name(
        first_name=first_name,
        recording_ctx=recording_ctx,
        candidates_payload=payloads,
        user_id=user_id,
    )
    meta.update({"method": "ai", "confidence": conf, "reason": reason, "contact_id": cid})
    if not cid:
        return None, meta
    for c in candidates:
        if str(c.id) == cid:
            return c, meta
    return None, {**meta, "method": "ai_miss"}


async def _resolve_or_create_contact_by_name(
    db: AsyncSession,
    *,
    user_id: UUID,
    display_name: str,
    contacts: List[Contact],
    name_index: Dict[str, str],
    source: str = "plaud_transcript_mention",
    recording_ctx: Optional[Dict[str, Any]] = None,
    disambiguation_log: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Contact, bool]:
    """
    Return (contact, created_now).

    Full names / unique index hits resolve deterministically.
    First-name-only mentions with multiple homonyms use context+AI; on abstain,
    create a provisional first-name-only contact (never random merge).
    """
    parsed = parse_plaud_speaker_label(display_name)
    key = parsed["name_key"] or _norm_name(display_name)
    first_name_only = _is_first_name_only(key)
    ctx = recording_ctx or {}

    if key in name_index:
        cid = name_index[key]
        for c in contacts:
            if str(c.id) == cid:
                return c, False
        existing = await db.get(Contact, UUID(cid))
        if existing:
            return existing, False

    # Multi-token containment only (never first-name ⊂ full-name — that races homonyms)
    if not first_name_only:
        for idx_key, cid in sorted(name_index.items(), key=lambda x: len(x[0]), reverse=True):
            if " " not in idx_key:
                continue
            if idx_key in key or key in idx_key:
                for c in contacts:
                    if str(c.id) == cid:
                        return c, False

    if first_name_only:
        candidates = contacts_sharing_first_name(contacts, key)
        if candidates:
            chosen, dmeta = await _resolve_first_name_among_candidates(
                db,
                user_id=user_id,
                first_name=key,
                candidates=candidates,
                recording_ctx=ctx,
            )
            if disambiguation_log is not None:
                disambiguation_log.append(dmeta)
            if chosen is not None:
                return chosen, False
            # Abstain → provisional new contact below
            source = "plaud_transcript_mention_provisional_first_name"

    first = (parsed["first_name"] or display_name.split()[0])[:255]
    last = (parsed["last_name"] or " ".join(display_name.split()[1:]))[:255] or None
    contact = Contact(
        first_name=first,
        last_name=last,
        created_by=user_id,
        enrichment_status="pending",
        confidence_level="low",
        notes=f"Auto-creato da menzione in transcript Plaud ({display_name})"[:2000],
    )
    contact.profile_data = {
        PROFILE_PLAUD_IDENTITY_KEY: {
            "raw_label": display_name,
            "person_name": parsed["person_name"] or display_name,
            "name_key": key,
            "role_org": parsed["role_org"],
            "source": source,
            "provisional_first_name": first_name_only,
        },
    }
    db.add(contact)
    await db.flush()
    contacts.append(contact)
    name_index[key] = str(contact.id)
    full = _norm_name(f"{first} {last or ''}")
    if full:
        name_index[full] = str(contact.id)
    logger.info(
        "Plaud auto-created contact %s from transcript mention %r provisional=%s",
        contact.id,
        display_name,
        first_name_only,
    )
    return contact, True


async def map_generic_speakers_from_transcript(
    db: AsyncSession,
    *,
    diarized: Dict[str, Any],
    user_id: UUID,
    speaker_map: Dict[str, str],
    contacts: List[Contact],
    name_index: Dict[str, str],
    extra_text: Optional[str] = None,
    auto_create: bool = True,
    meeting_title: Optional[str] = None,
    disambiguation_log: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[Dict[str, str], List[str], List[str]]:
    """
    When speakers are still generic (Speaker 1/2), infer identity from transcript
    mentions / self-intros and match or auto-create contacts.
    Returns (updated_map, created_ids, resolved_generic_labels).
    """
    hints = extract_speaker_mention_hints(diarized, extra_text=extra_text)
    recording_ctx = build_recording_context(
        diarized=diarized,
        extra_text=extra_text,
        meeting_title=meeting_title,
        speaker_map=speaker_map,
        contacts=contacts,
    )
    global_names = list(hints.get("__global__") or [])
    used_contact_ids = {str(v) for v in speaker_map.values() if v}
    # Names already used as mapped speaker person names
    used_name_keys: Set[str] = set()
    for label, cid in speaker_map.items():
        if not is_generic_speaker_label(label):
            used_name_keys.add(parse_plaud_speaker_label(label)["name_key"])
        for c in contacts:
            if str(c.id) == str(cid):
                used_name_keys.add(_norm_name(f"{c.first_name or ''} {c.last_name or ''}"))

    created: List[str] = []
    resolved: List[str] = []
    out = dict(speaker_map)

    unmapped_generic = sorted(
        l for l in collect_speaker_labels(diarized) if is_generic_speaker_label(l) and not out.get(l)
    )

    def pick_name_for_label(label: str) -> Optional[str]:
        local = [n for n in (hints.get(label) or []) if _norm_name(n) not in used_name_keys]
        # Prefer multi-token names from self-intro
        local.sort(key=lambda n: (0 if len(n.split()) >= 2 else 1, -len(n)))
        if local:
            return local[0]
        return None

    async def _resolve(
        name: str,
        *,
        source: str,
    ) -> Tuple[Contact, bool]:
        # Refresh co-participants in context as map fills
        recording_ctx["other_participants"] = build_recording_context(
            diarized=diarized,
            extra_text=extra_text,
            meeting_title=meeting_title,
            speaker_map=out,
            contacts=contacts,
        )["other_participants"]
        return await _resolve_or_create_contact_by_name(
            db,
            user_id=user_id,
            display_name=name,
            contacts=contacts,
            name_index=name_index,
            source=source,
            recording_ctx=recording_ctx,
            disambiguation_log=disambiguation_log,
        )

    # Pass 1: strong per-speaker hints
    for label in unmapped_generic:
        name = pick_name_for_label(label)
        if not name:
            continue
        if not auto_create and _norm_name(name) not in name_index:
            continue
        contact, was_created = await _resolve(name, source="plaud_transcript_self_intro")
        cid = str(contact.id)
        if cid in used_contact_ids:
            continue
        out[label] = cid
        used_contact_ids.add(cid)
        used_name_keys.add(_norm_name(name))
        resolved.append(label)
        if was_created:
            created.append(cid)

    # Pass 2: remaining generics ← remaining global multi-token names (1:1)
    still = [l for l in unmapped_generic if not out.get(l)]
    pool = [
        n
        for n in global_names
        if _norm_name(n) not in used_name_keys and len(n.split()) >= 2
    ]
    for label, name in zip(still, pool):
        if not auto_create and _norm_name(name) not in name_index:
            continue
        contact, was_created = await _resolve(name, source="plaud_transcript_mention")
        cid = str(contact.id)
        if cid in used_contact_ids:
            continue
        out[label] = cid
        used_contact_ids.add(cid)
        used_name_keys.add(_norm_name(name))
        resolved.append(label)
        if was_created:
            created.append(cid)

    # Pass 2b: first-name-only globals for still-unmapped generics (AI / deterministic)
    still = [l for l in unmapped_generic if not out.get(l)]
    first_only_pool = [
        n
        for n in global_names
        if _norm_name(n) not in used_name_keys and _is_first_name_only(n)
    ]
    for label, name in zip(still, first_only_pool):
        if not auto_create and _norm_name(name) not in name_index:
            continue
        contact, was_created = await _resolve(name, source="plaud_transcript_first_name")
        cid = str(contact.id)
        if cid in used_contact_ids:
            continue
        out[label] = cid
        used_contact_ids.add(cid)
        used_name_keys.add(_norm_name(name))
        resolved.append(label)
        if was_created:
            created.append(cid)

    # Pass 3: register leftover mentioned people as participants (synthetic labels)
    leftover = [
        n
        for n in global_names
        if _norm_name(n) not in used_name_keys and len(n.split()) >= 2
    ][:8]
    for name in leftover:
        if not auto_create and _norm_name(name) not in name_index:
            continue
        contact, was_created = await _resolve(
            name, source="plaud_transcript_mentioned_participant"
        )
        cid = str(contact.id)
        if cid in used_contact_ids:
            continue
        synth = f"__mention__{_norm_name(name).replace(' ', '_')}"
        out[synth] = cid
        used_contact_ids.add(cid)
        used_name_keys.add(_norm_name(name))
        if was_created:
            created.append(cid)

    return out, created, resolved


async def ensure_speakers_mapped_to_contacts(
    db: AsyncSession,
    *,
    diarized: Dict[str, Any],
    user_id: UUID,
    existing_map: Optional[Dict[str, Any]] = None,
    candidate_contact_ids: Optional[List[UUID]] = None,
    auto_create: bool = True,
    extra_text: Optional[str] = None,
    meeting_title: Optional[str] = None,
    solo_or_self_only: bool = False,
    self_contact_id: Optional[str] = None,
    user_full_name: Optional[str] = None,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """
    Full speaker→contact resolution: name match, voice match, auto-create named
    Plaud speakers, then transcript-mention resolution for generic Speaker N.
    Returns (speaker_map, stats).

    When solo_or_self_only (or auto-detected), skip creating/enriching external
    contacts and map dialog speakers to the personal-area self twin only.
    """
    detected_solo, solo_reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        speaker_contact_map=existing_map,
        self_contact_id=self_contact_id,
        user_full_name=user_full_name,
    )
    solo = bool(solo_or_self_only or detected_solo)
    if solo:
        speaker_map = apply_solo_self_speaker_map(
            diarized=diarized,
            self_contact_id=self_contact_id,
            existing_map=existing_map,
        )
        labels = collect_dialog_speaker_labels(diarized)
        return speaker_map, {
            "matched_labels": list(speaker_map.keys()),
            "created_contact_ids": [],
            "mention_resolved_generics": [],
            "first_name_disambiguation": [],
            "unmapped_generic": sorted(
                l for l in labels if is_generic_speaker_label(l) and l not in speaker_map
            ),
            "mapped_count": len(speaker_map),
            "solo_or_self_only": True,
            "solo_reason": solo_reason or "forced",
        }

    contacts_q = select(Contact).where(Contact.created_by == user_id)
    if candidate_contact_ids:
        contacts_q = select(Contact).where(Contact.id.in_(candidate_contact_ids))
    contacts = list((await db.execute(contacts_q)).scalars().all())
    name_index = build_name_index(contacts)

    name_map = match_speakers_by_name(diarized, name_index)
    emb_map = await match_speakers_to_contacts(
        db,
        diarized=diarized,
        candidate_contact_ids=candidate_contact_ids,
        created_by=user_id,
    )
    speaker_map: Dict[str, str] = {}
    speaker_map = merge_speaker_maps(speaker_map, name_map)  # type: ignore[assignment]
    speaker_map = merge_speaker_maps(speaker_map, emb_map)  # type: ignore[assignment]
    speaker_map = merge_speaker_maps(existing_map, speaker_map)  # type: ignore[assignment]

    labels = collect_speaker_labels(diarized)
    meta_by_label = collect_speaker_meta(diarized)
    created: List[str] = []
    matched = list(speaker_map.keys())
    mention_resolved: List[str] = []
    disambiguation_log: List[Dict[str, Any]] = []

    if auto_create:
        for label in sorted(labels):
            if label in speaker_map and speaker_map.get(label):
                continue
            if is_generic_speaker_label(label):
                continue
            # First-name-only renamed labels with homonyms → never random-pick
            parsed = parse_plaud_speaker_label(label)
            if _is_first_name_only(parsed["name_key"]):
                homonyms = contacts_sharing_first_name(contacts, parsed["name_key"])
                if homonyms:
                    ctx = build_recording_context(
                        diarized=diarized,
                        extra_text=extra_text,
                        meeting_title=meeting_title,
                        speaker_map=speaker_map,
                        contacts=contacts,
                    )
                    chosen, dmeta = await _resolve_first_name_among_candidates(
                        db,
                        user_id=user_id,
                        first_name=parsed["name_key"],
                        candidates=homonyms,
                        recording_ctx=ctx,
                    )
                    disambiguation_log.append(dmeta)
                    if chosen is not None:
                        speaker_map[label] = str(chosen.id)
                        continue
                    # Abstain: provisional contact rather than wrong merge
            contact = await _create_contact_from_plaud_speaker(
                db,
                user_id=user_id,
                label=label,
                meta=meta_by_label.get(label) or {},
            )
            speaker_map[label] = str(contact.id)
            created.append(str(contact.id))
            contacts.append(contact)
            name_index = build_name_index(contacts)

    # Generic Speaker N ← transcript names / summary partecipanti
    speaker_map, mention_created, mention_resolved = await map_generic_speakers_from_transcript(
        db,
        diarized=diarized,
        user_id=user_id,
        speaker_map=speaker_map,
        contacts=contacts,
        name_index=name_index,
        extra_text=extra_text,
        auto_create=auto_create,
        meeting_title=meeting_title,
        disambiguation_log=disambiguation_log,
    )
    created.extend(mention_created)

    # Prefer self twin when a speaker label matches the account user's name
    if self_contact_id:
        speaker_map = apply_self_name_to_speaker_map(
            diarized=diarized,
            speaker_map=speaker_map,
            self_contact_id=self_contact_id,
            user_full_name=user_full_name,
        )

    # Re-check after mapping: all speakers → self twin
    post_solo, post_reason = is_solo_or_self_only_meeting(
        diarized=diarized,
        speaker_contact_map=speaker_map,
        self_contact_id=self_contact_id,
        user_full_name=user_full_name,
    )
    if post_solo and self_contact_id:
        speaker_map = apply_solo_self_speaker_map(
            diarized=diarized,
            self_contact_id=self_contact_id,
            existing_map=speaker_map,
        )
        solo = True
        solo_reason = post_reason

    stats = {
        "matched_labels": matched,
        "created_contact_ids": created,
        "mention_resolved_generics": mention_resolved,
        "first_name_disambiguation": disambiguation_log,
        "unmapped_generic": sorted(
            l for l in labels if is_generic_speaker_label(l) and l not in speaker_map
        ),
        "mapped_count": len([v for v in speaker_map.values() if v]),
        "solo_or_self_only": bool(solo),
        "solo_reason": solo_reason if solo else "",
    }
    return {str(k): str(v) for k, v in speaker_map.items() if v}, stats


async def persist_speaker_assignments(
    db: AsyncSession,
    *,
    meeting_id: UUID,
    speaker_contact_map: Dict[str, Any],
    diarized: Optional[Dict[str, Any]],
) -> int:
    """
    When speakers are mapped to contacts, store embeddings / embeddingKey on contacts and
    set MeetingParticipant.voice_id for attendance linkage.
    """
    if not isinstance(speaker_contact_map, dict) or not speaker_contact_map:
        return 0
    embeddings = {}
    if isinstance(diarized, dict) and isinstance(diarized.get("speaker_embeddings"), dict):
        embeddings = diarized["speaker_embeddings"]
    meta_by_label = collect_speaker_meta(diarized)

    updated = 0
    seen_contact_ids: Set[UUID] = set()
    for label, contact_id_raw in speaker_contact_map.items():
        # Skip synthetic mention / utility keys — only dialog speaker labels.
        if not label or str(label).startswith("__"):
            continue
        if not contact_id_raw:
            continue
        try:
            contact_id = UUID(str(contact_id_raw))
        except (TypeError, ValueError):
            continue

        contact = await db.get(Contact, contact_id)
        if not contact:
            continue

        meta = meta_by_label.get(str(label)) or {}
        emb = embeddings.get(label) if isinstance(embeddings, dict) else None
        if not isinstance(emb, list):
            emb = meta.get("embedding")
        emb_list = None
        if isinstance(emb, list) and emb:
            emb_list = [float(x) for x in emb if isinstance(x, (int, float))]

        pd = dict(contact.profile_data) if isinstance(contact.profile_data, dict) else {}
        voice = dict(pd.get(PROFILE_VOICE_KEY)) if isinstance(pd.get(PROFILE_VOICE_KEY), dict) else {}
        voice["voice_id"] = str(label)
        voice["source"] = "plaud"
        if meta.get("embedding_key"):
            voice["embedding_key"] = str(meta["embedding_key"])
        if emb_list:
            voice["embedding"] = emb_list
            voice["embedding_dim"] = len(emb_list)
        meetings = voice.get("confirmed_meeting_ids")
        if not isinstance(meetings, list):
            meetings = []
        mid = str(meeting_id)
        if mid not in meetings:
            meetings = (meetings + [mid])[-50:]
        voice["confirmed_meeting_ids"] = meetings
        pd[PROFILE_VOICE_KEY] = voice

        ident = dict(pd.get(PROFILE_PLAUD_IDENTITY_KEY)) if isinstance(pd.get(PROFILE_PLAUD_IDENTITY_KEY), dict) else {}
        parsed = parse_plaud_speaker_label(str(label))
        if not parsed["is_generic"]:
            ident.setdefault("raw_label", parsed["raw_label"])
            ident.setdefault("person_name", parsed["person_name"])
            ident.setdefault("name_key", parsed["name_key"])
            if parsed["role_org"]:
                ident["role_org"] = parsed["role_org"]
            if meta.get("original_speaker"):
                ident["original_speaker"] = meta["original_speaker"]
            if meta.get("embedding_key"):
                ident["embedding_key"] = meta["embedding_key"]
            ident["source"] = ident.get("source") or "plaud"
            pd[PROFILE_PLAUD_IDENTITY_KEY] = ident

        contact.profile_data = pd
        flag_modified(contact, "profile_data")

        # Deduplicate pending inserts when multiple labels map to one contact.
        if contact_id in seen_contact_ids:
            updated += 1
            continue
        existing = await db.execute(
            select(MeetingParticipant).where(
                MeetingParticipant.meeting_id == meeting_id,
                MeetingParticipant.contact_id == contact_id,
            )
        )
        row = existing.scalar_one_or_none()
        if row is None:
            db.add(
                MeetingParticipant(
                    meeting_id=meeting_id,
                    contact_id=contact_id,
                    voice_id=str(label),
                )
            )
            seen_contact_ids.add(contact_id)
        else:
            row.voice_id = str(label)
            seen_contact_ids.add(contact_id)
        updated += 1

    return updated
