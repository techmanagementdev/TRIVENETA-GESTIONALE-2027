"""
Knowledge graph service — aggregates all contact data into nodes + edges.

Graph structure uses ClusterHub aggregator nodes to reduce edge clutter:
  Person → Hub:Meetings → Meeting1 → Topic1, Decision1, Risk1
         → Hub:Tags     → Tag1, Tag2
         → Hub:Groups   → Group1
         → Hub:Docs     → Doc1, Doc2
         → Hub:Psych    → PsychProfile1
         → Hub:OSINT    → OSINTData1

This keeps Person.degree ≤ 6 regardless of data volume, enabling
ForceAtlas2 to produce clean orbital clusters in the frontend.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

import httpx
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.contact import Contact, ContactDocument, OSINTData
from app.models.meeting import Meeting, MeetingParticipant, MeetingDocument, MeetingAnalysis
from app.services.ai_usage import openrouter_usage_payload, record_openrouter_usage
from app.models.tag import Tag, ContactTag, InterestGroup, ContactInterestGroup
from app.models.psychometric import PsychometricProfile

logger = logging.getLogger(__name__)


def _node(label: str, node_id: str, props: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "node", "data": {"id": node_id, "label": label, "properties": props}}


def _edge(eid: str, src: str, tgt: str, rel_type: str, props: Optional[Dict] = None) -> Dict[str, Any]:
    return {
        "type": "relationship",
        "data": {"id": eid, "sourceId": src, "targetId": tgt, "type": rel_type, "properties": props or {}},
    }


def _topic_id(text: str) -> str:
    return "topic_" + hashlib.md5(text.lower().strip().encode()).hexdigest()[:12]


_HUB_CONFIGS = {
    "meetings":  {"icon": "🎙", "color": "#d97706", "label_it": "Riunioni"},
    "tags":      {"icon": "🏷", "color": "#4b5563", "label_it": "Tag"},
    "groups":    {"icon": "👥", "color": "#7c3aed", "label_it": "Gruppi"},
    "documents": {"icon": "📎", "color": "#374151", "label_it": "Documenti"},
    "psych":     {"icon": "🧠", "color": "#be185d", "label_it": "Psicometria"},
    "osint":     {"icon": "🔍", "color": "#0e9f8e", "label_it": "OSINT"},
}


async def build_contact_graph(contact_id: str, db: AsyncSession) -> Dict[str, Any]:
    """
    Return {"nodes": [...], "edges": [...]} for the contact's knowledge graph.
    Uses ClusterHub nodes to keep Person degree low for clean ForceAtlas2 layout.
    """
    uid = UUID(contact_id) if isinstance(contact_id, str) else contact_id
    nodes: List[Dict] = []
    edges: List[Dict] = []
    seen_topics: Dict[str, int] = {}
    person_id = f"person_{uid}"

    # ── Person ────────────────────────────────────────────────────────────────
    contact = (await db.execute(select(Contact).where(Contact.id == uid))).scalar_one_or_none()
    if not contact:
        return {"nodes": [], "edges": []}

    name = " ".join(filter(None, [contact.first_name, contact.last_name])) or "Contatto"
    nodes.append(_node("Person", person_id, {
        "name": name,
        "confidence": contact.confidence_level or "low",
        "province": contact.province or "",
        "email": contact.email or "",
        "isCenter": True,
        "created_at": contact.created_at.isoformat() if contact.created_at else None,
    }))

    # ── Helper: add cluster hub if items exist ────────────────────────────────
    def _add_hub(category: str, count: int) -> str:
        cfg = _HUB_CONFIGS[category]
        hub_id = f"hub_{category}"
        label = f"{cfg['icon']} {cfg['label_it']} ({count})"
        nodes.append(_node("ClusterHub", hub_id, {
            "name": label,
            "category": category,
            "count": count,
            "color": cfg["color"],
        }))
        edges.append(_edge(
            f"e_hub_{category}_{uid}", person_id, hub_id,
            "HAS_CLUSTER", {"weight": 3.0},
        ))
        return hub_id

    # ── Tags ──────────────────────────────────────────────────────────────────
    tag_rows: List[Tuple[Any, Any]] = []
    for ct, tag in (await db.execute(
        select(ContactTag, Tag).join(Tag, Tag.id == ContactTag.tag_id)
        .where(ContactTag.contact_id == uid)
    )).all():
        tag_rows.append((ct, tag))

    if tag_rows:
        hub_id = _add_hub("tags", len(tag_rows))
        for ct, tag in tag_rows:
            nid = f"tag_{tag.id}"
            nodes.append(_node("Tag", nid, {
                "name": tag.name, "category": tag.category or "",
                "color": tag.color or "#6b7280", "level": ct.level or "",
            }))
            edges.append(_edge(
                f"e_tag_{uid}_{tag.id}", hub_id, nid,
                "HAS_TAG", {"level": ct.level or "", "weight": 2.0},
            ))

    # ── Interest groups ───────────────────────────────────────────────────────
    group_rows: List[Tuple[Any, Any]] = []
    for cig, grp in (await db.execute(
        select(ContactInterestGroup, InterestGroup)
        .join(InterestGroup, InterestGroup.id == ContactInterestGroup.interest_group_id)
        .where(ContactInterestGroup.contact_id == uid)
    )).all():
        group_rows.append((cig, grp))

    if group_rows:
        hub_id = _add_hub("groups", len(group_rows))
        for cig, grp in group_rows:
            nid = f"group_{grp.id}"
            nodes.append(_node("InterestGroup", nid, {
                "name": grp.name, "role": cig.role or "member",
                "description": grp.description or "",
            }))
            edges.append(_edge(
                f"e_grp_{uid}_{grp.id}", hub_id, nid,
                "MEMBER_OF", {"role": cig.role or "", "weight": 2.0},
            ))

    # ── Tag ↔ Group cross-links ───────────────────────────────────────────────
    # When an InterestGroup.tag_id matches one of the contact's tags, draw a
    # direct edge so the graph shows why the group and tag are semantically linked.
    contact_tag_node_ids = {f"tag_{tag.id}" for _, tag in tag_rows}
    for _, grp in group_rows:
        if grp.tag_id:
            tag_nid = f"tag_{grp.tag_id}"
            grp_nid = f"group_{grp.id}"
            if tag_nid in contact_tag_node_ids:
                edges.append(_edge(
                    f"e_tagged_grp_{grp.id}",
                    grp_nid, tag_nid,
                    "TAGGED_GROUP", {"weight": 1.2},
                ))

    # ── Meetings + analysis ───────────────────────────────────────────────────
    meeting_rows: List[Tuple[Any, Any]] = []
    for mp, mtg in (await db.execute(
        select(MeetingParticipant, Meeting)
        .join(Meeting, Meeting.id == MeetingParticipant.meeting_id)
        .where(MeetingParticipant.contact_id == uid)
        .order_by(Meeting.start_time.asc())
    )).all():
        meeting_rows.append((mp, mtg))

    if meeting_rows:
        hub_id = _add_hub("meetings", len(meeting_rows))
        for mp, mtg in meeting_rows:
            mtg_nid = f"meeting_{mtg.id}"
            date_str = mtg.start_time.isoformat() if mtg.start_time else ""
            year = mtg.start_time.year if mtg.start_time else None
            nodes.append(_node("Meeting", mtg_nid, {
                "name": mtg.title or "Riunione",
                "date": date_str, "year": year,
                "status": mtg.status or "",
                "main_topic": mtg.main_topic or "",
                "has_transcription": bool(mtg.transcription),
            }))
            edges.append(_edge(
                f"e_part_{uid}_{mtg.id}", hub_id, mtg_nid,
                "PARTICIPATED_IN", {"date": date_str, "weight": 2.0},
            ))

            # Meeting documents
            for mdoc in (await db.execute(
                select(MeetingDocument).where(MeetingDocument.meeting_id == mtg.id)
            )).scalars().all():
                dnid = f"mdoc_{mdoc.id}"
                nodes.append(_node("Document", dnid, {
                    "name": mdoc.file_name or "file", "source": "meeting",
                    "mime_type": mdoc.mime_type or "", "date": date_str,
                    "meeting_id": str(mtg.id),
                }))
                edges.append(_edge(
                    f"e_mdoc_{mtg.id}_{mdoc.id}", mtg_nid, dnid,
                    "HAS_DOCUMENT", {"weight": 1.5},
                ))

            # Meeting analysis: topics / decisions / risks
            ana = (await db.execute(
                select(MeetingAnalysis)
                .where(and_(
                    MeetingAnalysis.meeting_id == mtg.id,
                    MeetingAnalysis.analysis_type == "meeting_dashboard_v1",
                ))
                .order_by(MeetingAnalysis.created_at.desc()).limit(1)
            )).scalar_one_or_none()

            if ana and isinstance(ana.data, dict):
                main = ana.data.get("main_details", {})
                topics = (main.get("topics") or main.get("topic_tags") or [])[:6]
                for topic in topics:
                    if not topic or not isinstance(topic, str):
                        continue
                    tid = _topic_id(topic)
                    freq = seen_topics.get(tid, 0) + 1
                    seen_topics[tid] = freq
                    if freq == 1:
                        nodes.append(_node("Topic", tid, {"name": topic, "frequency": 1}))
                    else:
                        for n in nodes:
                            if n["data"]["id"] == tid:
                                n["data"]["properties"]["frequency"] = freq
                                break
                    edges.append(_edge(f"e_disc_{mtg.id}_{tid}", mtg_nid, tid, "DISCUSSED", {"weight": 1.5}))

                for i, dec in enumerate((ana.data.get("decisions_actions") or [])[:4]):
                    if not isinstance(dec, dict) or not dec.get("what"):
                        continue
                    dnid = f"decision_{mtg.id}_{i}"
                    nodes.append(_node("Decision", dnid, {
                        "name": dec["what"][:80], "who": dec.get("who") or "",
                        "when": dec.get("when") or "", "status": dec.get("status") or "",
                        "date": date_str,
                    }))
                    edges.append(_edge(f"e_dec_{mtg.id}_{i}", mtg_nid, dnid, "LED_TO", {"weight": 1.5}))

                for i, risk in enumerate((ana.data.get("risks_criticalities") or [])[:3]):
                    if not risk or not isinstance(risk, str):
                        continue
                    rnid = f"risk_{mtg.id}_{i}"
                    nodes.append(_node("Risk", rnid, {
                        "name": risk[:80], "date": date_str,
                    }))
                    edges.append(_edge(f"e_risk_{mtg.id}_{i}", mtg_nid, rnid, "FLAGGED_RISK", {"weight": 1.5}))

    # ── Contact documents ─────────────────────────────────────────────────────
    cdoc_rows = (await db.execute(
        select(ContactDocument).where(ContactDocument.contact_id == uid)
    )).scalars().all()

    if cdoc_rows:
        hub_id = _add_hub("documents", len(cdoc_rows))
        for cdoc in cdoc_rows:
            dnid = f"cdoc_{cdoc.id}"
            nodes.append(_node("Document", dnid, {
                "name": cdoc.file_name or "file", "source": "contact",
                "mime_type": cdoc.mime_type or "", "title": cdoc.title or "",
            }))
            edges.append(_edge(f"e_cdoc_{uid}_{cdoc.id}", hub_id, dnid, "HAS_DOCUMENT", {"weight": 2.0}))

    # ── Psychometric profiles ─────────────────────────────────────────────────
    psych_rows = (await db.execute(
        select(PsychometricProfile).where(PsychometricProfile.contact_id == uid)
    )).scalars().all()

    if psych_rows:
        hub_id = _add_hub("psych", len(psych_rows))
        for psych in psych_rows:
            pnid = f"psych_{psych.id}"
            nodes.append(_node("PsychProfile", pnid, {
                "name": psych.profile_type or "Profilo",
                "confidence_level": psych.confidence_level or "",
                "source": psych.source or "",
            }))
            edges.append(_edge(f"e_psych_{uid}_{psych.id}", hub_id, pnid, "HAS_PSYCH", {"weight": 2.0}))

    # ── OSINT data ────────────────────────────────────────────────────────────
    osint_rows = (await db.execute(
        select(OSINTData).where(OSINTData.contact_id == uid)
    )).scalars().all()

    if osint_rows:
        hub_id = _add_hub("osint", len(osint_rows))
        for osint in osint_rows:
            onid = f"osint_{osint.id}"
            pd = osint.processed_data or {}
            oname = (isinstance(pd, dict) and (pd.get("title") or pd.get("name"))) or \
                    f"{osint.source or 'OSINT'}/{osint.data_type or 'data'}"
            nodes.append(_node("OSINTData", onid, {
                "name": str(oname)[:80], "source": osint.source or "",
                "data_type": osint.data_type or "",
                "confidence_score": str(osint.confidence_score or ""),
            }))
            edges.append(_edge(f"e_osint_{uid}_{osint.id}", hub_id, onid, "OSINT_FOUND", {"weight": 2.0}))

    return {"nodes": nodes, "edges": edges}


# ── Graph intelligence AI ──────────────────────────────────────────────────────

_INTEL_SYSTEM = """Sei un analista di intelligence politica.
Ricevi il grafo di conoscenza di una persona.
Identifica pattern nascosti, rischi strategici, connessioni inattese e opportunità.

OUTPUT OBBLIGATORIO — solo JSON valido, nessun testo esterno:
{
  "insights": [
    {
      "id": "insight_1",
      "title": "titolo breve max 60 char",
      "summary": "spiegazione 1-2 frasi concrete basate sui dati",
      "type": "pattern|risk|opportunity|connection|timeline",
      "connected_node_ids": ["id1", "id2"],
      "confidence": 0.85
    }
  ]
}

Massimo 8 insight. Solo insights specifici e fondati sui dati forniti."""


def _graph_summary(graph: Dict[str, Any]) -> str:
    by_label: Dict[str, List[str]] = {}
    for n in graph.get("nodes", []):
        lbl = n["data"]["label"]
        if lbl == "ClusterHub":
            continue
        nm = n["data"]["properties"].get("name", n["data"]["id"])
        by_label.setdefault(lbl, []).append(f"{nm} [{n['data']['id']}]")

    lines = ["=== NODI ==="]
    for lbl, names in by_label.items():
        lines.append(f"\n{lbl} ({len(names)}):")
        for nm in names[:15]:
            lines.append(f"  - {nm}")

    lines.append("\n=== RELAZIONI (campione) ===")
    for e in graph.get("edges", []):
        if e["data"]["type"] == "HAS_CLUSTER":
            continue
        d = e["data"]
        lines.append(f"{d['sourceId']} --{d['type']}--> {d['targetId']}")
        if len(lines) > 80:
            break

    return "\n".join(lines)


async def run_graph_intelligence(contact_name: str, graph: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    api_key = str(getattr(settings, "OPENROUTER_API_KEY", "") or "").strip()
    if not api_key:
        return None

    prompt = (
        f"Analizza il grafo di conoscenza di: {contact_name}\n\n"
        f"{_graph_summary(graph)}\n\n"
        "Identifica max 8 insight strategici. Usa gli ID esatti dei nodi in connected_node_ids."
    )
    base = str(getattr(settings, "OPENROUTER_BASE_URL", "") or "https://openrouter.ai/api/v1").rstrip("/")
    timeout = max(30, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 120)))
    models_raw = str(getattr(settings, "OPENROUTER_MODEL_CANDIDATES", "") or "")
    models = [m.strip() for m in models_raw.split(",") if m.strip()] or [
        "deepseek/deepseek-chat:free",
        "meta-llama/llama-3.3-70b-instruct:free",
        "qwen/qwen-2.5-72b-instruct:free",
    ]
    headers: Dict[str, str] = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    site = str(getattr(settings, "OPENROUTER_SITE_URL", "") or "").strip()
    app_name = str(getattr(settings, "OPENROUTER_APP_NAME", "") or "OSINT Intelligence").strip()
    if site:
        headers["HTTP-Referer"] = site
    if app_name:
        headers["X-Title"] = app_name

    async with httpx.AsyncClient(timeout=timeout) as client:
        for model in models:
            try:
                _t0 = time.monotonic()
                r = await client.post(f"{base}/chat/completions", headers=headers, json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": _INTEL_SYSTEM},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.15,
                    "response_format": {"type": "json_object"},
                    **openrouter_usage_payload(),
                })
                if r.status_code >= 400:
                    logger.warning("Graph intelligence %s: status %s", model, r.status_code)
                    continue
                body = r.json()
                choices = body.get("choices") or []
                if not choices:
                    continue
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage"),
                    module="knowledge_graph",
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                msg = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
                content = msg.get("content", "") if isinstance(msg, dict) else ""
                if isinstance(content, list):
                    content = "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
                content = content.strip()
                try:
                    parsed = json.loads(content)
                    if isinstance(parsed, dict):
                        return parsed
                except Exception:
                    m = re.search(r"\{.*\}", content, flags=re.S)
                    if m:
                        try:
                            parsed = json.loads(m.group(0))
                            if isinstance(parsed, dict):
                                return parsed
                        except Exception:
                            pass
            except Exception as exc:
                logger.warning("Graph intelligence %s exception: %s", model, exc)
    return None
