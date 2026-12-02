"""
Project AI Chatbot router — context-aware advisor.
Token-optimized: summaries only, no raw transcripts, history capped, session continuity via summaries.
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
from typing import Optional, List, Any, Dict, AsyncGenerator, Tuple
from uuid import UUID
from datetime import datetime, timezone, date
import json
import time
import httpx
import logging

from app.database import get_db
from app.models.user import User
from app.models.project import Project, Phase, Task
from app.models.meeting import Meeting, MeetingAnalysis
from app.models.appointment_task_link import AppointmentTaskLink
from app.models.chatbot import ChatSession
from app.models.contact import Contact
from app.core.security import verify_token
from app.core.config import settings
from app.services.ai_usage import (
    enforce_ai_budget,
    openrouter_usage_payload,
    record_openrouter_usage,
    set_usage_context,
)
from app.services.project_access import fetch_accessible_project

logger = logging.getLogger(__name__)
router = APIRouter()

# Railway kills TCP connections at 60s — stay well under it
_RAIL_KILL_SEC   = 60
_TIER1_TIMEOUT   = 40   # first attempt budget (seconds)
_TIER2_TIMEOUT   = 10   # fallback budget (seconds) — 40+10+overhead < 55 < 60
_CONTEXT_MAX     = 5200  # room for all phases + signal tasks + meeting intel
_BUSINESS_CTX_MAX = 1200  # max chars of user business profile context
_PRESET_MAX_TOKENS = 850  # short but denser answers (2 strategic buttons)
_CHAT_MAX_TOKENS = 3000

# ---------------------------------------------------------------------------
# System prompts — short strategic insight, no task laundry lists
# ---------------------------------------------------------------------------

_SYS_LANG = (
    "LINGUA: Rispondi ESCLUSIVAMENTE in italiano. NON usare l'inglese. "
    "Qualunque sia la lingua dell'utente, la tua risposta deve essere in italiano. "
    "Solo markdown conciso, niente JSON.\n\n"
)

_SYS_GUARDRAILS = (
    "\n\nREGOLE ANTI-FLUFF (obbligatorie):\n"
    "- Max ~12 righe / ~180 parole. Elenco puntato. Zero preamboli.\n"
    "- NON ripetere l'elenco task già in PROJECT DATA. Non fare status report della board.\n"
    "- Solo insight strategici: decisioni, rischi, opportunità, sequenza, implicazioni.\n"
    "- Usa TUTTE le fasi (PORTFOLIO TRACKS + PHASE ROLLUP), non solo la fase con più task.\n"
    "- Contesto minimo o pieno: SEMPRE dai insight utili. Con dati magri: inferisci da nomi fasi, "
    "PORTFOLIO TRACKS, STRATEGIC SNAPSHOT e DATA GAPS; prefissa le ipotesi con 'ASSUNZIONE:'. "
    "NON rispondere 'non ci sono abbastanza dati' / 'servono più dettagli'.\n"
    "- Non inventare competitor, cifre di mercato o fatti esterni non presenti nei dati.\n"
    "- Niente luoghi comuni ('comunicare meglio', 'monitorare', 'allineare') senza azione specifica.\n"
)

_SYS_RULES = (
    "\nCHIARIMENTO: Solo nelle chat libere (non preset), se la domanda è ambigua fai UNA domanda "
    "(prefisso '→'). Nei preset: ZERO domande di follow-up — chiudi con la mossa/implicazione."
)

# Kept for legacy clients / free-chat default — not advertised as a UI button.
_SYS_ADVISOR = (
    _SYS_LANG
    + "Sei un advisor strategico di portafoglio/progetto (non un task tracker).\n"
    "Output obbligatorio:\n"
    "**Diagnosi:** 1 frase sullo stato tra le fasi (dove è bloccato il valore).\n"
    "**Rischi:** max 2, con implicazione di business (non elenco task).\n"
    "**Mossa:** 1 decisione / sequenza prioritaria ora (cita fase o traccia, non tutta la board).\n"
    "**Gap:** 1 riga solo se i dati sono magri (cosa manca per alzare la qualità)."
    + _SYS_GUARDRAILS
    + _SYS_RULES
)

_SYS_MARKET = (
    _SYS_LANG
    + "Sei un analista di mercato e posizionamento di portafoglio per QUESTO progetto.\n"
    "I nomi delle fasi = tracce commerciali/verticali (PORTFOLIO TRACKS): trattale come "
    "portfolio di opportunità, anche se i task sono pochi o assenti.\n"
    "Output obbligatorio (tutte le sezioni, anche con DATA GAPS):\n"
    "**Posizionamento:** settore, offerta, target, geografia — da GOAL/DESC, USER BUSINESS PROFILE, "
    "meeting intel e nomi fasi (ASSUNZIONE: se inferito).\n"
    "**Portafoglio:** come le tracce si posizionano tra loro (focus vs dispersione; quale traccia "
    "merita priorità commerciale ora e perché).\n"
    "**Opportunità:** max 2 di mercato (domanda, canale, pricing, partnership, sequenza go-to-market). "
    "NON scrivere 'chiudere il task X'.\n"
    "**Rischio di mercato:** 1 (competitivo, regolatorio, domanda, timing, concentrazione su un deal).\n"
    "**Mossa commerciale:** 1 scelta concreta questa settimana (chi/cosa/dove — non generica).\n"
    "Se riunioni irrilevanti o profilo magro: dichiaralo in ½ riga e procedi con ASSUNZIONE. "
    "Niente competitor inventati."
    + _SYS_GUARDRAILS
    + _SYS_RULES
)

_SYS_WIN_FASTER = (
    _SYS_LANG
    + "Sei un acceleratore di esecuzione: aiuti a vincere più in fretta su QUESTO progetto "
    "(valore commerciale + avanzamento cross-fase, non produttività generica).\n"
    "Assorbi anche la lettura strategica del portafoglio: dove si blocca il valore tra le fasi.\n"
    "Output obbligatorio (tutte le sezioni, anche con DATA GAPS):\n"
    "**Diagnosi:** 1 frase — dove è bloccato il valore ora (tra le tracce/fasi).\n"
    "**Collo di bottiglia:** 1 (decisione, dipendenza, owner, fase vuota che blocca le altre — "
    "non lista task).\n"
    "**Accelerazione:** 3 azioni max, ordinate per impatto×velocità, specifiche a questo progetto "
    "(cita traccia/fase quando utile).\n"
    "**Sequenza:** cosa sblocca cosa tra le fasi / tracce.\n"
    "**Rischio esecuzione:** 1 implicazione di business se non si accelera.\n"
    "Con fasi vuote o pochi task: ragiona sulle tracce e sullo snapshot; usa ASSUNZIONE:. "
    "Niente consigli generici di produttività."
    + _SYS_GUARDRAILS
    + _SYS_RULES
)

_SYS_MAP = {
    "ai_advisor": _SYS_ADVISOR,  # legacy resolve only
    "market_insight": _SYS_MARKET,
    "win_faster": _SYS_WIN_FASTER,
}

_PRESET_MSG = {
    "ai_advisor": (  # legacy clients only
        "Analisi strategica. Usa TUTTE le fasi e STRATEGIC SNAPSHOT. "
        "Diagnosi + rischi + unica mossa. Conciso. Niente elenco task."
    ),
    "market_insight": (
        "Analisi di mercato/portafoglio. Usa profilo, GOAL/DESC, riunioni, PORTFOLIO TRACKS "
        "e STRATEGIC SNAPSHOT. Posizionamento + priorità tra tracce + 2 opportunità + rischio + "
        "mossa commerciale. Se magri: ASSUNZIONE: — resta utile. Niente elenco task."
    ),
    "win_faster": (
        "Come vincere più in fretta: diagnosi cross-fase + collo di bottiglia + 3 mosse ad alto "
        "impatto + sequenza + rischio se si ritarda. Usa tutte le tracce/snapshot. "
        "Se magri: ASSUNZIONE:. Niente restyling della board."
    ),
}

_SYS_SUMMARIZE = (
    "Estrai un riepilogo compatto della sessione da questa conversazione. "
    "Formato (max 200 parole totali):\n"
    "ARGOMENTI: [argomenti principali separati da virgole]\n"
    "DECISIONI: [conclusioni chiave o azioni concordate]\n"
    "APERTI: [domande irrisolte o elementi in sospeso]\n"
    "CONTESTO: [obiettivi, preoccupazioni, specifiche del progetto menzionate dall'utente]\n"
    "Solo fatti. Niente riempitivo. Niente JSON."
)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class ChatMessage(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatRequest(BaseModel):
    message: Optional[str] = None
    preset: Optional[str] = None
    history: Optional[List[ChatMessage]] = []
    session_context: Optional[List[str]] = []  # summaries from past sessions (newest first)
    business_context: Optional[str] = None  # user org profile from /account/profile


class SaveSessionRequest(BaseModel):
    session_id: Optional[str] = None   # frontend UUID — used to deduplicate
    title: Optional[str] = None
    summary: Optional[str] = None
    messages: List[ChatMessage] = []
    turn_count: int = 0
    ended: bool = False                # mark session as ended


class SummarizeRequest(BaseModel):
    history: List[ChatMessage]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clean(s) -> str:
    return str(s).strip() if s else ""


def resolve_preset(preset: Optional[str], message: Optional[str] = None) -> str:
    """
    Resolve which strategic preset is active.
    UI exposes market_insight + win_faster; ai_advisor remains for legacy clients.
    Accepts explicit preset keys; falls back to heuristics for old clients
    that embedded long Italian instruction prompts as the user message.
    """
    key = _clean(preset)
    if key in _PRESET_MSG:
        return key
    msg_l = _clean(message).lower()
    if not msg_l:
        return ""
    if "consulente strategico" in msg_l or "vantaggi competitivi" in msg_l:
        return "market_insight"
    if "accelerazione dei progetti" in msg_l or "impatto stimato" in msg_l:
        return "win_faster"
    if "project manager senior" in msg_l or "prossimo obiettivo" in msg_l:
        return "ai_advisor"
    # Short labels from the frontend (button text as message)
    if msg_l in ("analisi di mercato",):
        return "market_insight"
    if msg_l in (
        "come vincere più in fretta?",
        "come vincere più in fretta",
        "come accelerare",
    ):
        return "win_faster"
    if msg_l in ("analisi progetto",):
        return "ai_advisor"
    return ""


def _openrouter_models() -> List[str]:
    from app.services.meeting_analysis_service import _openrouter_models as _base
    return _base()


def _task_due_date(t: Task) -> Optional[date]:
    if t.end_date:
        return t.end_date if isinstance(t.end_date, date) else None
    if t.due_datetime:
        dt = t.due_datetime
        return dt.date() if hasattr(dt, "date") else None
    return None


def _is_overdue(t: Task, today: date) -> bool:
    if (t.status or "todo") == "done":
        return False
    due = _task_due_date(t)
    return bool(due and due < today)


def _contact_name(c: Optional[Contact]) -> str:
    if not c:
        return ""
    return _clean(f"{c.first_name or ''} {c.last_name or ''}")


def _signal_rank(t: Task, today: date) -> Tuple[int, int]:
    """Lower = more important for strategic context."""
    status = t.status or "todo"
    prio = (t.priority or "media").lower()
    overdue = _is_overdue(t, today)
    prio_score = 0 if prio == "alta" else (1 if prio == "media" else 2)
    if overdue:
        return (0, prio_score)
    if status == "in_progress":
        return (1, prio_score)
    if prio == "alta":
        return (2, prio_score)
    planned = int(t.planned_progress or 0)
    actual = int(t.actual_progress or 0)
    if planned - actual >= 20:
        return (3, prio_score)
    if status != "done":
        return (4, prio_score)
    return (9, prio_score)


def _format_open_task(t: Task, phase_name: str, assignee: str, today: date) -> str:
    status = t.status or "todo"
    name = _clean(t.name) or "(senza nome)"
    bits = [f"fase:{phase_name}", status]
    if t.priority:
        bits.append(str(t.priority))
    due = _task_due_date(t)
    if due:
        bits.append(("SCADUTO:" if due < today else "due:") + str(due))
    planned = int(t.planned_progress or 0)
    actual = int(t.actual_progress or 0)
    if planned or actual:
        bits.append(f"progresso:{actual}/{planned}%")
    if assignee:
        bits.append(f"owner:{assignee}")
    line = f"  - {name} ({', '.join(bits)})"
    note = _clean(t.note) or _clean(t.description)
    if note:
        line += f"\n      nota: {note[:160]}"
    return line


def _extract_meeting_intel(ana_data: dict, meeting: Meeting) -> List[str]:
    """Pull strategic signals from meeting analysis — not just short_summary."""
    out: List[str] = []
    main = ana_data.get("main_details") if isinstance(ana_data.get("main_details"), dict) else {}
    summary = _clean(main.get("short_summary") or meeting.ai_summary or meeting.transcription_summary)
    if summary:
        out.append(f"    Summary: {summary[:320]}")
    topics = main.get("topics") or main.get("topic_tags") or []
    if isinstance(topics, list) and topics:
        out.append("    Topics: " + ", ".join(str(x) for x in topics[:6]))

    risks = ana_data.get("risks_criticalities") or []
    if isinstance(risks, list):
        for r in risks[:3]:
            txt = _clean(r) if not isinstance(r, dict) else _clean(r.get("text") or r.get("risk") or r.get("what"))
            if txt:
                out.append(f"    Risk: {txt[:160]}")

    sr = ana_data.get("strategic_report") if isinstance(ana_data.get("strategic_report"), dict) else {}
    overview = _clean(sr.get("general_overview"))
    lever = _clean(sr.get("strategic_lever"))
    if overview:
        out.append(f"    Overview: {overview[:280]}")
    if lever:
        out.append(f"    Lever: {lever[:220]}")
    actions = sr.get("output_actions") if isinstance(sr.get("output_actions"), list) else []
    for a in actions[:2]:
        if isinstance(a, dict):
            act = _clean(a.get("action") or a.get("theme"))
            horizon = _clean(a.get("horizon"))
            if act:
                out.append(f"    Action: {act[:160]}" + (f" [{horizon}]" if horizon else ""))

    econ = ana_data.get("economic_numeric_aspects") or []
    if isinstance(econ, list):
        for e in econ[:2]:
            if isinstance(e, dict):
                val = _clean(e.get("value"))
                ctx = _clean(e.get("context") or e.get("meaning"))
                if val or ctx:
                    out.append(("    Numeric: " + f"{val} {ctx}".strip())[:180])

    decisions = ana_data.get("decisions_actions") or []
    if isinstance(decisions, list):
        for d in decisions[:3]:
            if isinstance(d, dict):
                what = _clean(d.get("what"))[:140]
                who = _clean(d.get("who"))
                if what:
                    out.append(f"    Decision: {what}" + (f" ({who})" if who else ""))
    return out


async def _build_context(db: AsyncSession, project_id: str) -> str:
    """
    Strategic project context across ALL phases:
    rollups + signal open work + meeting intel + explicit data gaps.
    Avoids dumping done-task laundry lists that the UI already shows.
    """
    try:
        pid = UUID(project_id)
    except Exception:
        logger.warning("Chatbot _build_context: invalid project_id=%r", project_id)
        return ""

    try:
        project = await db.get(Project, pid)
        if not project:
            logger.info("Chatbot _build_context: project not found project_id=%s", project_id)
            return ""

        today = datetime.now(timezone.utc).date()
        lines: list[str] = [f"PROJECT: {project.name or '?'}"]
        desc = _clean(project.description)
        if desc:
            lines.append(f"GOAL/DESC: {desc[:500]}")
        else:
            lines.append("GOAL/DESC: (mancante)")

        phases_q = await db.execute(
            select(Phase).where(Phase.project_id == pid).order_by(Phase.phase_order)
        )
        phases = list(phases_q.scalars().all())
        logger.debug("Chatbot _build_context: project=%s phases=%d", project_id, len(phases))

        phase_tasks: List[Tuple[Phase, List[Task]]] = []
        all_tasks: List[Task] = []
        assignee_ids: List[UUID] = []
        for phase in phases:
            tasks_q = await db.execute(
                select(Task).where(Task.phase_id == phase.id).order_by(Task.task_order)
            )
            tasks = list(tasks_q.scalars().all())
            phase_tasks.append((phase, tasks))
            all_tasks.extend(tasks)
            for t in tasks:
                if t.assigned_to:
                    assignee_ids.append(t.assigned_to)

        contact_map: Dict[UUID, Contact] = {}
        if assignee_ids:
            cq = await db.execute(select(Contact).where(Contact.id.in_(list(set(assignee_ids)))))
            contact_map = {c.id: c for c in cq.scalars().all()}

        # --- Portfolio tracks first (phase names are high-signal even with zero tasks) ---
        track_names = [_clean(ph.name) or "?" for ph, _ in phase_tasks]
        if track_names:
            lines.append(
                "\nPORTFOLIO TRACKS (nomi fasi = tracce/opportunità/verticali; usa sempre tutte):"
            )
            lines.append("  " + " | ".join(track_names))

        # --- Phase rollup (always include EVERY phase) ---
        lines.append("\nPHASE ROLLUP (tutte le fasi):")
        total_done = 0
        empty_phases = 0
        active_tracks: List[str] = []
        empty_track_names: List[str] = []
        for phase, tasks in phase_tasks:
            named = [t for t in tasks if _clean(t.name)]
            done = sum(1 for t in tasks if (t.status or "todo") == "done")
            open_n = len(tasks) - done
            overdue_n = sum(1 for t in tasks if _is_overdue(t, today))
            in_prog = sum(1 for t in tasks if (t.status or "") == "in_progress")
            total_done += done
            pname = _clean(phase.name) or "?"
            if not tasks:
                empty_phases += 1
                empty_track_names.append(pname)
            elif open_n > 0:
                active_tracks.append(pname)
            avg_actual = (
                int(sum(int(t.actual_progress or 0) for t in tasks) / len(tasks)) if tasks else 0
            )
            avg_planned = (
                int(sum(int(t.planned_progress or 0) for t in tasks) / len(tasks)) if tasks else 0
            )
            lines.append(
                f"  [{phase.phase_order}] {pname} — "
                f"{done}/{len(tasks)} done, open:{open_n}, in_progress:{in_prog}, "
                f"overdue:{overdue_n}, avg_progress:{avg_actual}/{avg_planned}%"
                + (" (fase vuota)" if not tasks else "")
                + (
                    f" (task senza nome:{len(tasks) - len(named)})"
                    if named and len(named) < len(tasks)
                    else ""
                )
            )

        # --- Signal open work across phases (compact — not full board dump) ---
        open_tasks = [t for t in all_tasks if (t.status or "todo") != "done" and _clean(t.name)]
        open_tasks.sort(key=lambda t: _signal_rank(t, today))
        phase_name_by_id = {ph.id: (ph.name or "?") for ph, _ in phase_tasks}

        # Pre-digested snapshot so the model synthesizes instead of regurgitating tasks
        lines.append("\nSTRATEGIC SNAPSHOT:")
        lines.append(f"  tracks_total: {len(track_names)}")
        lines.append(
            f"  tracks_with_open_work: {len(active_tracks)}"
            + (f" ({', '.join(active_tracks[:8])})" if active_tracks else "")
        )
        if empty_track_names:
            lines.append(f"  tracks_empty_unstarted: {', '.join(empty_track_names[:8])}")
        overdue_open = [t for t in open_tasks if _is_overdue(t, today)]
        if overdue_open:
            bits = []
            for t in overdue_open[:4]:
                bits.append(
                    f"{_clean(t.name)}@{phase_name_by_id.get(t.phase_id, '?')}"
                )
            lines.append(f"  overdue_open: {'; '.join(bits)}")
        if open_tasks:
            top = open_tasks[0]
            lines.append(
                "  top_signal: "
                f"{_clean(top.name)} @ {phase_name_by_id.get(top.phase_id, '?')} "
                f"[{top.status or 'todo'}/{top.priority or 'media'}]"
            )
        else:
            lines.append("  top_signal: (nessun task aperto nominato — ragiona sulle tracce)")

        lines.append("\nSIGNAL WORK (max 12 critiche — NON è la board completa):")
        if not open_tasks:
            lines.append("  (nessun task aperto con nome)")
        else:
            for t in open_tasks[:12]:
                owner = _contact_name(contact_map.get(t.assigned_to)) if t.assigned_to else ""
                lines.append(
                    _format_open_task(t, phase_name_by_id.get(t.phase_id, "?"), owner, today)
                )

        # --- Meeting intel linked via appointments ---
        meeting_count = 0
        useful_meeting_intel = 0
        all_task_ids = [t.id for t in all_tasks]
        if all_task_ids:
            try:
                from app.models.property import Appointment

                links_q = await db.execute(
                    select(AppointmentTaskLink).where(
                        AppointmentTaskLink.task_id.in_(all_task_ids[:120])
                    )
                )
                links = links_q.scalars().all()
                appt_ids = list({lnk.appointment_id for lnk in links})
                if appt_ids:
                    appts_q = await db.execute(
                        select(Appointment).where(Appointment.id.in_(appt_ids))
                    )
                    appts = appts_q.scalars().all()
                    meeting_ids = list({a.meeting_id for a in appts if a.meeting_id})

                    # Prefer meetings that have analysis; keep chronological-ish order
                    scored: List[Tuple[int, Any, Meeting, Optional[dict]]] = []
                    for mid in meeting_ids:
                        meeting = await db.get(Meeting, mid)
                        if not meeting:
                            continue
                        ana_q = await db.execute(
                            select(MeetingAnalysis)
                            .where(MeetingAnalysis.meeting_id == mid)
                            .order_by(MeetingAnalysis.created_at.desc())
                            .limit(1)
                        )
                        ana = ana_q.scalar_one_or_none()
                        data = ana.data if ana and isinstance(ana.data, dict) else None
                        # Prefer analyses with strategic_report / decisions over empty shells
                        quality = 0
                        if data:
                            sr = data.get("strategic_report") if isinstance(data.get("strategic_report"), dict) else {}
                            if _clean(sr.get("strategic_lever") or sr.get("general_overview")):
                                quality = 2
                            elif data.get("decisions_actions") or data.get("risks_criticalities"):
                                quality = 1
                        start = meeting.start_time or meeting.created_at
                        scored.append((quality, start, meeting, data))

                    def _meet_sort_key(item: Tuple[int, Any, Meeting, Optional[dict]]):
                        has_intel, start, _, _ = item
                        ts = 0.0
                        if start is not None:
                            try:
                                ts = start.timestamp()
                            except Exception:
                                ts = 0.0
                        return (has_intel, ts)

                    scored.sort(key=_meet_sort_key, reverse=True)
                    if scored:
                        lines.append("\nMEETING INTEL (legate al progetto):")
                    for _, _, meeting, data in scored[:10]:
                        meeting_count += 1
                        title = _clean(meeting.title) or "?"
                        when = ""
                        if meeting.start_time:
                            when = meeting.start_time.date().isoformat()
                        lines.append(f"  [{title}]" + (f" @{when}" if when else ""))
                        if data:
                            intel = _extract_meeting_intel(data, meeting)
                            joined = " ".join(intel).lower()
                            thin_intel = any(
                                frag in joined
                                for frag in (
                                    "troppo breve",
                                    "frammentario",
                                    "poco chiaro",
                                    "nessuna analisi",
                                    "non permette",
                                )
                            )
                            if intel and not thin_intel:
                                useful_meeting_intel += 1
                                lines.extend(intel)
                            elif intel:
                                lines.append("    (analisi presente ma scarsa/irrilevante al progetto)")
                            else:
                                lines.append("    (analisi presente ma senza segnali utili)")
                        else:
                            note = _clean(meeting.description or meeting.ai_summary or meeting.transcription_summary)
                            if note:
                                lines.append(f"    Notes: {note[:220]}")
                            else:
                                lines.append("    (nessuna analisi)")
            except Exception as e:
                logger.warning("Chatbot _build_context: meeting/appointment lookup failed: %s", e, exc_info=True)

        # --- Explicit gaps so the model does not invent ---
        gaps: List[str] = []
        if not desc:
            gaps.append("descrizione progetto assente")
        if not phases:
            gaps.append("nessuna fase")
        if empty_phases and empty_phases == len(phases):
            gaps.append("tutte le fasi senza task")
        elif empty_phases:
            gaps.append(f"{empty_phases} fasi vuote")
        if not all_tasks:
            gaps.append("nessun task")
        elif not open_tasks and total_done == len(all_tasks):
            gaps.append("tutti i task chiusi — pochi segnali operativi aperti")
        if meeting_count == 0:
            gaps.append("nessuna riunione collegata ai task")
        elif useful_meeting_intel == 0:
            gaps.append("riunioni collegate ma senza intel strategica utilizzabile")
        unnamed = sum(1 for t in all_tasks if not _clean(t.name))
        if unnamed:
            gaps.append(f"{unnamed} task senza nome")
        dated = sum(1 for t in all_tasks if _task_due_date(t))
        if all_tasks and dated == 0:
            gaps.append("nessuna scadenza sui task")

        lines.append("\nDATA GAPS: " + ("; ".join(gaps) if gaps else "nessuno critico"))

        return "\n".join(lines)
    except Exception as e:
        logger.error("Chatbot _build_context: unexpected error project_id=%s: %s", project_id, e, exc_info=True)
        return ""


def _sse_text(text: str) -> str:
    """Wrap a text chunk in OpenAI-compatible SSE delta format."""
    return "data: " + json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": None}]}) + "\n\n"


def _sse_done() -> str:
    return "data: [DONE]\n\n"


async def _stream_ai(
    messages: list,
    max_tokens: int = 1500,
    usage_user_id: Optional[str] = None,
    temperature: float = 0.3,
) -> AsyncGenerator[str, None]:
    """
    Stream an OpenRouter chat completion as SSE.
    Falls back through models; if all fail, yields an error SSE message.
    No hard timeout on the stream itself — Railway timeout is solved by returning
    headers immediately (first byte < 1s).
    """
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        logger.error("Chatbot stream: OPENROUTER_API_KEY not set")
        yield _sse_text("AI non configurata (OPENROUTER_API_KEY mancante).")
        yield _sse_done()
        return

    models = _openrouter_models()
    if not models:
        logger.error("Chatbot stream: no models configured")
        yield _sse_text("AI non configurata (nessun modello OpenRouter configurato).")
        yield _sse_done()
        return

    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    headers: dict = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "X-Title": "OSINT Project Advisor",
    }
    site = _clean(getattr(settings, "OPENROUTER_SITE_URL", ""))
    if site:
        headers["HTTP-Referer"] = site

    for model in models:
        logger.info("Chatbot stream trying model=%s", model)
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
                        "temperature": temperature,
                        **openrouter_usage_payload(),
                    },
                ) as r:
                    if r.status_code >= 400:
                        body = await r.aread()
                        logger.warning("Chatbot stream %s status=%s body=%s", model, r.status_code, body[:200])
                        continue
                    token_count = 0
                    async for line in r.aiter_lines():
                        if not line:
                            continue
                        if line.startswith("data: "):
                            raw = line[6:]
                            if raw.strip() == "[DONE]":
                                yield _sse_done()
                                logger.info("Chatbot stream done model=%s tokens_approx=%d", model, token_count)
                                await record_openrouter_usage(
                                    model=model,
                                    usage=usage_data,
                                    module="project_chatbot",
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
                        module="project_chatbot",
                        user_id=usage_user_id,
                        duration_ms=int((time.monotonic() - _t0) * 1000),
                    )
                    return
        except httpx.TimeoutException:
            logger.warning("Chatbot stream %s: connect/read timeout", model)
        except Exception as e:
            logger.warning("Chatbot stream %s: %s", model, e, exc_info=True)

    logger.error("Chatbot stream: all models failed")
    yield _sse_text("Servizio AI non disponibile al momento. Riprova tra qualche minuto.")
    yield _sse_done()


async def _call_ai(
    messages: list,
    timeout: int = 60,
    max_tokens: int = 600,
    usage_user_id: Optional[str] = None,
) -> str:
    """Non-streaming OpenRouter call with model failover (used for session summaries)."""
    api_key = _clean(getattr(settings, "OPENROUTER_API_KEY", ""))
    if not api_key:
        return ""
    models = _openrouter_models()
    base = (_clean(getattr(settings, "OPENROUTER_BASE_URL", "")) or "https://openrouter.ai/api/v1").rstrip("/")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    for model in models:
        try:
            _t0 = time.monotonic()
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=10.0, read=float(timeout), write=10.0, pool=5.0)
            ) as client:
                r = await client.post(
                    f"{base}/chat/completions",
                    headers=headers,
                    json={
                        "model": model,
                        "messages": messages,
                        "stream": False,
                        "max_tokens": max_tokens,
                        "temperature": 0.2,
                        **openrouter_usage_payload(),
                    },
                )
                if r.status_code >= 400:
                    continue
                body = r.json()
                await record_openrouter_usage(
                    model=model,
                    usage=body.get("usage"),
                    module="project_chatbot",
                    user_id=usage_user_id,
                    duration_ms=int((time.monotonic() - _t0) * 1000),
                )
                return (body.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
        except Exception as e:
            logger.warning("Chatbot _call_ai %s: %s", model, e)
    return ""


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/projects/{project_id}/chat")
async def project_chat(
    project_id: str,
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """
    Streaming SSE chat endpoint.
    Returns headers immediately → Railway never times out waiting for first byte.
    Client receives token-by-token stream in OpenAI delta format.
    """
    preset_key = resolve_preset(body.preset, body.message)

    logger.info(
        "Chatbot request: project_id=%s user=%s preset=%r resolved=%r",
        project_id,
        getattr(current_user, "id", "?"),
        body.preset,
        preset_key or None,
    )

    # Validate synchronously before entering generator
    user_msg = _clean(body.message)
    if preset_key:
        user_msg = _PRESET_MSG[preset_key]
    if not user_msg:
        raise HTTPException(status_code=400, detail="message required")

    try:
        pid = UUID(project_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid project_id")
    await fetch_accessible_project(db, pid, current_user)
    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "project_chatbot")

    system_base = _SYS_MAP.get(preset_key, _SYS_ADVISOR)

    # Build project context synchronously (before streaming starts)
    try:
        context = await _build_context(db, project_id)
        if len(context) > _CONTEXT_MAX:
            context = context[:_CONTEXT_MAX] + "\n[contesto troncato]"
    except Exception as e:
        logger.error("Chatbot context error project_id=%s: %s", project_id, e, exc_info=True)
        context = ""

    logger.info("Chatbot context_len=%d project_id=%s", len(context), project_id)

    # Session summaries — presets start fresh
    session_ctx = [s[:600] for s in (body.session_context or [])[:3] if s] if not preset_key else []

    # Build message list
    sys = system_base
    if context:
        sys += "\n\nPROJECT DATA:\n" + context
    biz_ctx = _clean(body.business_context)
    if biz_ctx:
        if len(biz_ctx) > _BUSINESS_CTX_MAX:
            biz_ctx = biz_ctx[:_BUSINESS_CTX_MAX] + "\n[contesto profilo troncato]"
        sys += "\n\nUSER BUSINESS PROFILE:\n" + biz_ctx
    if session_ctx:
        sys += "\n\nPREVIOUS SESSION CONTEXT:\n"
        for i, s in enumerate(session_ctx, 1):
            sys += f"[Session -{i}]: {s}\n"

    messages: list = [{"role": "system", "content": sys}]
    # Presets ignore chat history — strategic snapshot, not conversational drift
    if not preset_key:
        for h in (body.history or [])[-12:]:
            if h.role in ("user", "assistant"):
                messages.append({"role": h.role, "content": h.content[:2000]})
    messages.append({"role": "user", "content": user_msg})

    max_tokens = _PRESET_MAX_TOKENS if preset_key else _CHAT_MAX_TOKENS
    logger.info(
        "Chatbot streaming: project_id=%s messages=%d sys_len=%d max_tokens=%d",
        project_id, len(messages), len(sys), max_tokens,
    )

    return StreamingResponse(
        _stream_ai(
            messages,
            max_tokens=max_tokens,
            usage_user_id=str(current_user.id),
            temperature=0.2 if preset_key else 0.3,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx/Railway buffering
        },
    )


@router.post("/projects/{project_id}/summarize-session")
async def summarize_session(
    project_id: str,
    body: SummarizeRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Generate a compact summary of a chat session for session continuity."""
    try:
        pid = UUID(project_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid project_id")
    await fetch_accessible_project(db, pid, current_user)

    if not body.history:
        return {"summary": ""}

    # Build a flat transcript (cap at 8000 chars to stay within token budget)
    transcript_parts = []
    total = 0
    for m in body.history:
        line = f"{m.role.upper()}: {m.content}"
        if total + len(line) > 8000:
            break
        transcript_parts.append(line)
        total += len(line)

    transcript = "\n".join(transcript_parts)

    prompt = (
        f"TRASCRIZIONE CONVERSAZIONE:\n{transcript}\n\n"
        "Produci il riepilogo della sessione seguendo il formato nelle istruzioni."
    )

    timeout = max(20, int(getattr(settings, "MEETING_ANALYSIS_TIMEOUT_SEC", 140)))
    messages = [
        {"role": "system", "content": _SYS_SUMMARIZE},
        {"role": "user", "content": prompt},
    ]

    summary = await _call_ai(messages, timeout, usage_user_id=str(current_user.id))
    return {"summary": summary or ""}


# ---------------------------------------------------------------------------
# Session persistence endpoints
# ---------------------------------------------------------------------------

def _session_to_dict(s: ChatSession) -> Dict[str, Any]:
    return {
        "id": str(s.id),
        "project_id": str(s.project_id),
        "title": s.title or "",
        "summary": s.summary or "",
        "messages": s.messages or [],
        "turn_count": s.turn_count or 0,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "ended_at": s.ended_at.isoformat() if s.ended_at else None,
    }


@router.get("/projects/{project_id}/sessions")
async def list_sessions(
    project_id: str,
    limit: int = 20,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Return the most recent chat sessions for the current user + project."""
    try:
        pid = UUID(project_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid project_id")

    await fetch_accessible_project(db, pid, current_user)

    q = await db.execute(
        select(ChatSession)
        .where(
            ChatSession.project_id == pid,
            ChatSession.user_id == current_user.id,
        )
        .order_by(ChatSession.created_at.desc())
        .limit(max(1, min(limit, 50)))
    )
    sessions = q.scalars().all()
    return [_session_to_dict(s) for s in sessions]


@router.post("/projects/{project_id}/sessions")
async def save_session(
    project_id: str,
    body: SaveSessionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Upsert a chat session. Matches on (project_id, user_id, frontend session_id stored in title prefix)."""
    try:
        pid = UUID(project_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid project_id")

    await fetch_accessible_project(db, pid, current_user)

    messages_json = [{"role": m.role, "content": m.content} for m in body.messages]
    turns = body.turn_count or sum(1 for m in body.messages if m.role == "user")

    # Try to find existing record by frontend session_id tag (stored as first chars of title)
    existing: Optional[ChatSession] = None
    if body.session_id:
        tag = f"[{body.session_id[:8]}]"
        q = await db.execute(
            select(ChatSession).where(
                ChatSession.project_id == pid,
                ChatSession.user_id == current_user.id,
                ChatSession.title.like(f"{tag}%"),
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
        return _session_to_dict(existing)

    session = ChatSession(
        project_id=pid,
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
    return _session_to_dict(session)


@router.delete("/projects/{project_id}/sessions/{session_db_id}")
async def delete_session(
    project_id: str,
    session_db_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    try:
        sid = UUID(session_db_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid session id")

    q = await db.execute(
        select(ChatSession).where(
            ChatSession.id == sid,
            ChatSession.user_id == current_user.id,
        )
    )
    s = q.scalar_one_or_none()
    if not s:
        raise HTTPException(status_code=404, detail="Session not found")
    await db.delete(s)
    await db.commit()
    return {"deleted": True}
