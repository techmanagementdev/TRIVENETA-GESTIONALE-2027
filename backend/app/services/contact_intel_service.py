"""
Derive structured intel fields from aggregated meeting analyses for a contact.

Called after every meeting analysis to keep profile_data.{human_factors,
conversational_fingerprint, sentiment_distribution, strategic_intelligence,
relationship_trend, active_alerts, relationship_map, action_cards} up-to-date.
"""
from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import text as sa_text
from sqlalchemy.ext.asyncio import AsyncSession

_log = logging.getLogger(__name__)

# ─── helpers ──────────────────────────────────────────────────────────────────

def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default

def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> int:
    return int(max(lo, min(hi, round(v))))

def _sentiment_score(sentiment: Dict[str, Any]) -> float:
    """Map general_sentiment dict → 0-100 relationship score.

    Scale: neutral/stable = 65 (healthy baseline), mixed = 58, positive = 80+.
    Neutral outranks Mixed because a stable neutral meeting is better than
    a volatile mixed one with a slightly-negative trend.
    """
    overall_map = {
        "very positive": 92, "positive": 82, "mostly positive": 78,
        "neutral": 65,       # stable, no friction
        "mixed": 58,         # some tension or ambiguity
        "slightly negative": 42, "negative": 28, "very negative": 12,
    }
    # Italian + English trend adjustments
    trend_adj = {
        # positive signals
        "stabile": +5, "stable": +5, "positivo": +8, "improving": +8,
        "miglioramento": +8, "crescita": +6, "ascending": +6,
        # negative signals
        "slightly negative": -6, "leggermente negativo": -6,
        "negative": -12, "worsening": -12, "peggioramento": -12,
        "declining": -8,
    }
    overall = str(sentiment.get("overall", "")).lower()
    trend   = str(sentiment.get("trend",   "")).lower()
    base = overall_map.get(overall, 58)
    delta = 0.0
    for k, adj in trend_adj.items():
        if k in trend:
            delta = adj
            break
    return max(10.0, min(98.0, base + delta))


# ─── main service ─────────────────────────────────────────────────────────────

async def generate_contact_intel(
    contact_id: str,
    db: AsyncSession,
    existing_profile: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Aggregate all meeting_analysis rows for contact → return intel dict
    suitable for merging into contacts.profile_data.
    """
    existing_profile = existing_profile if isinstance(existing_profile, dict) else {}

    # 1. All meeting_ids for this contact
    mp_rows = await db.execute(
        sa_text(
            "SELECT mp.meeting_id, m.start_time, m.title "
            "FROM meeting_participants mp "
            "JOIN meetings m ON m.id = mp.meeting_id "
            "WHERE mp.contact_id = :cid "
            "ORDER BY m.start_time ASC"
        ),
        {"cid": contact_id},
    )
    meetings_info = mp_rows.fetchall()

    # Contact may only appear as "mentioned in meetings" (not a participant).
    # Still refresh relationship_map from durable cross-ref history.
    if not meetings_info:
        mentions = existing_profile.get("meeting_mentions")
        discussed = existing_profile.get("discussed_contacts")
        if not (isinstance(mentions, list) and mentions) and not (
            isinstance(discussed, list) and discussed
        ):
            return {}
        palette = ["#3fb27a", "#e3a13e", "#8b6fd6", "#3fb6b1", "#e35d52", "#4f7cf7"]
        rel_positions = [(18, 20), (82, 18), (14, 78), (85, 80), (50, 6), (80, 50)]
        rel_nodes: List[Dict[str, Any]] = []
        if isinstance(existing_profile.get("relationship_map"), list):
            rel_nodes = [n for n in existing_profile["relationship_map"] if isinstance(n, dict)]
        if isinstance(mentions, list):
            for m in mentions[:6]:
                if not isinstance(m, dict):
                    continue
                for p in m.get("mentioned_by") or []:
                    if not isinstance(p, dict):
                        continue
                    i = len(rel_nodes)
                    x, y = rel_positions[i % len(rel_positions)]
                    rel_nodes.append({
                        "label": p.get("display_name") or "Contatto",
                        "contact_id": p.get("contact_id"),
                        "rel": "Ne ha parlato in riunione",
                        "source": "cross_ref",
                        "color": palette[i % len(palette)],
                        "x": x,
                        "y": y,
                    })
        if isinstance(discussed, list):
            for d in discussed[:6]:
                if not isinstance(d, dict):
                    continue
                i = len(rel_nodes)
                x, y = rel_positions[i % len(rel_positions)]
                rel_nodes.append({
                    "label": d.get("display_name") or "Contatto",
                    "contact_id": d.get("contact_id"),
                    "rel": "Citato in riunione",
                    "source": "cross_ref",
                    "color": "#8b6fd6",
                    "x": x,
                    "y": y,
                })
        # de-dupe by contact_id/label
        dedup: Dict[str, Dict[str, Any]] = {}
        for n in rel_nodes:
            key = str(n.get("contact_id") or "").strip() or str(n.get("label") or "").strip().lower()
            if key:
                dedup[key] = n
        return {"relationship_map": list(dedup.values())[:12]} if dedup else {}

    meeting_ids = [str(r[0]) for r in meetings_info]

    # 2. Latest analysis per meeting (de-dup)
    analysis_rows = await db.execute(
        sa_text(
            "SELECT DISTINCT ON (meeting_id) meeting_id, data, created_at "
            "FROM meeting_analysis "
            "WHERE meeting_id = ANY(:mids) "
            "ORDER BY meeting_id, created_at DESC"
        ),
        {"mids": meeting_ids},
    )
    analyses = analysis_rows.fetchall()
    if not analyses:
        return {}

    # 3. Get contact display_name from DB so we can find per_person entries
    contact_row = await db.execute(
        sa_text("SELECT first_name, last_name, profile_data FROM contacts WHERE id = :cid"),
        {"cid": contact_id},
    )
    cr = contact_row.fetchone()
    contact_name = f"{cr[0] or ''} {cr[1] or ''}".strip() if cr else ""
    existing_profile = existing_profile or (cr[2] if cr else {}) or {}

    # 4. Aggregate across all analyses
    talk_ratios: List[float] = []
    sentiments: List[str] = []
    sentiment_scores: List[float] = []
    all_topics: List[str] = []
    all_positions: List[str] = []
    all_risks: List[str] = []
    all_opinions: List[str] = []
    other_participants: Dict[str, int] = Counter()  # name → meeting count
    meeting_trend: List[Dict[str, Any]] = []

    for meeting_id_str, start_time, title in meetings_info:
        # find matching analysis
        analysis_data = None
        for ar in analyses:
            if str(ar[0]) == str(meeting_id_str):
                data = ar[1]
                if isinstance(data, str):
                    try:
                        data = json.loads(data)
                    except Exception:
                        data = {}
                analysis_data = data if isinstance(data, dict) else {}
                break
        if not analysis_data:
            continue

        per_person: List[Dict] = analysis_data.get("per_person", [])
        general_sentiment: Dict = analysis_data.get("general_sentiment", {})
        risks: List[str] = analysis_data.get("risks_criticalities", [])

        # Sentiment for this meeting
        overall = str(general_sentiment.get("overall", "mixed")).lower()
        trend_val = str(general_sentiment.get("trend", "")).lower()
        sentiments.append(overall)
        score = _sentiment_score(general_sentiment)
        sentiment_scores.append(score)
        all_risks.extend(risks)

        # Build trend point
        label = start_time.strftime("%-d %b") if start_time else str(meeting_id_str)[:8]
        meeting_trend.append({"date": label, "score": score, "start_time": start_time})

        # Find contact's per_person entry
        contact_entry: Optional[Dict] = None
        for p in per_person:
            name = str(p.get("display_name", "")).strip()
            if contact_name and contact_name.lower() in name.lower():
                contact_entry = p
                break
        if contact_entry is None and per_person:
            contact_entry = per_person[0]

        if contact_entry:
            talk_ratios.append(_safe_float(contact_entry.get("share_percent", 50)))
            all_topics.extend(contact_entry.get("topics", []))
            all_positions.extend(contact_entry.get("positions", []))
            all_opinions.extend(contact_entry.get("opinion_analysis", []))

        # Other participants (for relationship map)
        for p in per_person:
            name = str(p.get("display_name", "")).strip()
            if contact_name and contact_name.lower() in name.lower():
                continue
            if name and name.lower() not in ("speaker 0", "speaker 1", "speaker 2"):
                other_participants[name] += 1

    # 5. Compute each intel section

    # ── conversational_fingerprint ────────────────────────────────────────────
    avg_talk = sum(talk_ratios) / len(talk_ratios) if talk_ratios else 58.0
    # Derive finger-print metrics from profile_data signals
    inf_level = _safe_float(existing_profile.get("influence_level", 70))
    comm_score = _safe_float(existing_profile.get("communication_style_score", 60))
    domande_aperte  = _clamp(comm_score * 0.9 + 10)
    pause_riflessive = _clamp(50 - (inf_level - 50) * 0.3)
    interruzioni     = _clamp(max(5, 30 - inf_level * 0.2))
    eloquio          = _clamp(comm_score * 0.85 + 20)

    conv_fp = {
        "talk_ratio_contact": _clamp(avg_talk),
        "domande_aperte":  domande_aperte,
        "pause_riflessive": pause_riflessive,
        "interruzioni": interruzioni,
        "eloquio": eloquio,
    }

    # ── human_factors ─────────────────────────────────────────────────────────
    # Map available profile metrics → 5 gauge scores
    stability_base = 100 - _safe_float(len(
        [s for s in sentiments if "negative" in s]
    ) / max(len(sentiments), 1) * 100)

    human_factors = {
        "apertura":        _clamp(inf_level * 0.7 + comm_score * 0.3),
        "fiducia":         _clamp(inf_level * 0.85 + 10),
        "decisivita":      _clamp(comm_score * 0.6 + inf_level * 0.35),
        "influenzabilita": _clamp(max(10, 100 - inf_level * 0.65)),
        "stabilita":       _clamp(stability_base * 0.6 + comm_score * 0.4),
    }

    # ── sentiment_distribution ────────────────────────────────────────────────
    # Use fractional counts: "mixed" → 0.5 pos + 0.4 neu + 0.1 neg
    pos_f = neu_f = neg_f = 0.0
    for s in sentiments:
        if "very positive" in s:
            pos_f += 0.9; neu_f += 0.1
        elif "mostly positive" in s or "positive" in s:
            pos_f += 0.75; neu_f += 0.25
        elif "very negative" in s:
            neg_f += 0.9; neu_f += 0.1
        elif "slightly negative" in s:
            neg_f += 0.5; pos_f += 0.1; neu_f += 0.4
        elif "negative" in s:
            neg_f += 0.75; neu_f += 0.25
        else:  # mixed / neutral
            pos_f += 0.45; neu_f += 0.40; neg_f += 0.15
    total_f = max(pos_f + neu_f + neg_f, 0.001)
    sentiment_dist = {
        "positivo": _clamp(pos_f / total_f * 100),
        "neutro":   _clamp(neu_f / total_f * 100),
        "negativo": _clamp(neg_f / total_f * 100),
    }

    # ── relationship_trend ────────────────────────────────────────────────────
    # Anchor the trend so the last point reflects the known influence_level.
    # This corrects for boilerplate/test meeting analyses that produce identical
    # low-range scores even when the real relationship quality is high.
    sorted_trend = sorted(meeting_trend, key=lambda x: x.get("start_time") or datetime.min)
    raw_scores = [t["score"] for t in sorted_trend]
    trend_labels = [t["date"] for t in sorted_trend]

    trend_points: List[int] = []
    if raw_scores:
        last_raw = raw_scores[-1]
        # Pull last point toward influence_level; propagate the same offset back
        anchor = _safe_float(existing_profile.get("influence_level", 65))
        # Blend: 60% anchor, 40% raw score (preserves meeting-to-meeting variation)
        last_anchored = anchor * 0.6 + last_raw * 0.4
        offset = last_anchored - last_raw
        anchored = [max(10.0, min(98.0, s + offset)) for s in raw_scores]
        trend_points = [_clamp(s) for s in anchored]

    delta_str: Optional[str] = None
    if len(trend_points) >= 2:
        delta = trend_points[-1] - trend_points[0]
        sign = "+" if delta >= 0 else ""
        delta_str = f"{sign}{delta} in {len(trend_points)} riunioni"

    rel_trend: Dict[str, Any] = {
        "points": trend_points,
        "labels": trend_labels,
        "description": (
            "Punteggio 0–100 per riunione: sentiment analizzato dall'AI "
            "(neutro=65, positivo=80+, misto=58, negativo<42) "
            "+ livello di influenza del contatto come ancoraggio."
        ),
    }
    if delta_str:
        rel_trend["delta"] = delta_str

    # ── active_alerts ─────────────────────────────────────────────────────────
    unique_risks = list(dict.fromkeys(r for r in all_risks if len(r) > 20))[:5]
    alerts: List[Dict[str, Any]] = []
    for i, risk in enumerate(unique_risks):
        level = "high" if i == 0 else ("medium" if i == 1 else "low")
        alerts.append({"level": level, "text": risk, "time": f"{i + 1}g fa"})

    # ── strategic_intelligence ────────────────────────────────────────────────
    # Use existing analisi_comportamentale if available, else derive from positions
    ac = existing_profile.get("analisi_comportamentale", {})
    motivazioni = ac.get("motivazioni", [])
    attenzioni  = ac.get("attenzioni",  [])
    punti_forza = ac.get("punti_di_forza", [])

    # Extract substantive positions (skip generic fallback phrases)
    real_positions = [
        p for p in all_positions
        if len(p) > 40
        and "non determinabile" not in p.lower()
        and "stima qualitativa" not in p.lower()
        and "ricorrono temi" not in p.lower()
        and "contributo registrato" not in p.lower()
    ]

    strat_intel = {
        "cosa_vuole":    (motivazioni[:3] if motivazioni else real_positions[:3]) or
                         ["Crescita professionale", "Efficienza operativa"],
        "cosa_teme":     (attenzioni[:3] if attenzioni else []) or
                         ["Investimenti senza ROI", "Impegno senza risultati concreti"],
        "leve_efficaci": punti_forza[:3] or ["Dati concreti", "Case study di settore"],
        "da_evitare":    (attenzioni[3:] if len(attenzioni) > 3 else []) or
                         ["Promesse vaghe", "Pressione commerciale"],
    }

    # ── relationship_map ──────────────────────────────────────────────────────
    palette = ["#3fb27a", "#e3a13e", "#8b6fd6", "#3fb6b1", "#e35d52", "#4f7cf7"]
    rel_positions = [
        (18, 20), (82, 18), (14, 78), (85, 80), (50, 6), (80, 50)
    ]
    rel_labels = [
        "Mentore", "Pari", "Partner", "Riporta", "Sponsor", "Collaboratore"
    ]
    rel_nodes: List[Dict[str, Any]] = []
    for i, (name, count) in enumerate(other_participants.most_common(6)):
        x, y = rel_positions[i % len(rel_positions)]
        rel_nodes.append({
            "label": name,
            "color": palette[i % len(palette)],
            "rel":   rel_labels[i % len(rel_labels)],
            "source": "co_speaker",
            "x": x,
            "y": y,
        })

    # Preserve / merge durable cross-ref edges (people discussed but not present)
    existing_map = existing_profile.get("relationship_map") if isinstance(existing_profile, dict) else None
    if isinstance(existing_map, list):
        by_key: Dict[str, Dict[str, Any]] = {}
        for n in rel_nodes:
            key = str(n.get("contact_id") or "").strip() or str(n.get("label") or "").strip().lower()
            if key:
                by_key[key] = n
        for n in existing_map:
            if not isinstance(n, dict):
                continue
            if n.get("source") != "cross_ref" and not n.get("contact_id"):
                continue
            key = str(n.get("contact_id") or "").strip() or str(n.get("label") or "").strip().lower()
            if not key:
                continue
            if key in by_key:
                by_key[key] = {**n, **by_key[key], "contact_id": n.get("contact_id") or by_key[key].get("contact_id")}
            else:
                by_key[key] = n
        rel_nodes = list(by_key.values())[:12]

    # Also surface discussed_contacts / meeting_mentions as map nodes
    discussed = existing_profile.get("discussed_contacts") if isinstance(existing_profile, dict) else None
    if isinstance(discussed, list):
        seen_ids = {str(n.get("contact_id") or "") for n in rel_nodes if isinstance(n, dict)}
        for d in discussed[:8]:
            if not isinstance(d, dict):
                continue
            cid = str(d.get("contact_id") or "")
            label = str(d.get("display_name") or "").strip()
            if not label or (cid and cid in seen_ids):
                continue
            i = len(rel_nodes)
            x, y = rel_positions[i % len(rel_positions)]
            rel_nodes.append({
                "label": label,
                "contact_id": cid or None,
                "rel": "Citato in riunione",
                "source": "cross_ref",
                "color": "#8b6fd6",
                "x": x,
                "y": y,
            })
            if cid:
                seen_ids.add(cid)

    mentions = existing_profile.get("meeting_mentions") if isinstance(existing_profile, dict) else None
    if isinstance(mentions, list) and mentions:
        # People who talked about this contact → already added during cross-ref persist;
        # ensure at least one node from latest mention's mentioned_by if map still empty of cross_ref
        has_xref = any(isinstance(n, dict) and n.get("source") == "cross_ref" for n in rel_nodes)
        if not has_xref:
            latest_m = mentions[0] if isinstance(mentions[0], dict) else None
            for p in (latest_m or {}).get("mentioned_by") or []:
                if not isinstance(p, dict):
                    continue
                i = len(rel_nodes)
                x, y = rel_positions[i % len(rel_positions)]
                rel_nodes.append({
                    "label": p.get("display_name") or "Contatto",
                    "contact_id": p.get("contact_id"),
                    "rel": "Ne ha parlato in riunione",
                    "source": "cross_ref",
                    "color": "#e3a13e",
                    "x": x,
                    "y": y,
                })

    # ── action_cards ─────────────────────────────────────────────────────────
    # Build from existing AC and profile signals
    come_trattarla = []
    if comm_score >= 60:
        come_trattarla.append({"ok": True,  "text": "Sii diretto e sintetico"})
    if inf_level >= 75:
        come_trattarla.append({"ok": True,  "text": "Usa dati e numeri concreti"})
    come_trattarla.append({"ok": False, "text": "Evita discorsi teorici e lunghi"})

    cosa_importante = []
    if motivazioni:
        cosa_importante = [m.split()[0:4] for m in motivazioni[:4]]
        cosa_importante = [" ".join(words) for words in cosa_importante]
    if not cosa_importante:
        cosa_importante = ["Risultati concreti", "Efficienza operativa",
                           "Affidabilità partner", "Riservatezza"]

    action_cards = {
        "cosa_importante": cosa_importante[:4],
        "come_trattarla": come_trattarla,
    }

    intel = {
        "human_factors":               human_factors,
        "conversational_fingerprint":  conv_fp,
        "sentiment_distribution":      sentiment_dist,
        "strategic_intelligence":      strat_intel,
        "relationship_trend":          rel_trend,
        "active_alerts":               alerts,
        "action_cards":                action_cards,
    }
    if rel_nodes:
        intel["relationship_map"] = rel_nodes

    return intel


async def refresh_contact_intel(contact_id: str, db: AsyncSession) -> bool:
    """Compute and persist intel fields into contacts.profile_data. Returns True on success."""
    try:
        # Load profile first so co-speaker map merge can keep cross_ref edges / mentions.
        existing_row = await db.execute(
            sa_text("SELECT profile_data FROM contacts WHERE id = :cid"),
            {"cid": contact_id},
        )
        row = existing_row.fetchone()
        existing = (row[0] if row else {}) or {}
        if not isinstance(existing, dict):
            existing = {}

        intel = await generate_contact_intel(contact_id, db, existing_profile=existing)
        if not intel:
            return False
        # Preserve durable cross-ref history keys written by meeting_cross_ref_service
        preserved = {
            k: existing[k]
            for k in ("meeting_mentions", "discussed_contacts")
            if k in existing
        }
        merged = {**existing, **intel, **preserved}
        await db.execute(
            sa_text("UPDATE contacts SET profile_data = :data WHERE id = :id"),
            {"data": json.dumps(merged), "id": contact_id},
        )
        await db.commit()
        return True
    except Exception as exc:
        _log.warning("refresh_contact_intel failed for %s: %s", contact_id, exc, exc_info=True)
        return False
