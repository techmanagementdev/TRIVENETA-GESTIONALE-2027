"""
Projects, Phases, Tasks router for multiproject dashboard
"""

from fastapi import APIRouter, Depends, HTTPException, status, Query, Body
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, or_, and_, exists, func, cast, DateTime
from sqlalchemy.orm import selectinload
from pydantic import BaseModel
from typing import Optional, List, Dict, Iterable
from uuid import UUID
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.database import get_db
from app.models.user import User
from app.models.contact import Contact
from app.models.project import Project, Phase, Task, TaskActivity
from app.models.meeting import Meeting, MeetingAnalysis
from app.models.appointment_task_link import AppointmentTaskLink
from app.core.security import verify_token
from app.services.contact_access import contact_accessible_filter
from app.services.project_access import (
    fetch_accessible_project,
    fetch_accessible_task,
    project_accessible_filter,
)
from app.services.task_deadline_calendar import delete_task_deadline_calendar_if_any, sync_task_deadline_calendar
from app.services.project_news_service import (
    cleanup_project_news,
    resuggest_project_news_categories,
    seed_project_news_on_create,
)

router = APIRouter()

_IN_PROGRESS_STATES = frozenset({"in_progress"})

_ALLOWED_TASK_STATUSES = frozenset({"todo", "in_progress", "done"})
_ROME_TZ = ZoneInfo("Europe/Rome")


def _task_list_db_preorder():
    """Stable fetch order before in-Python Inizio sort (any deterministic order is fine)."""
    return Task.task_order.asc(), Task.created_at.desc()


def _effective_task_start(task: Task) -> Optional[datetime]:
    """Inizio: datetime if set, else midnight UTC of start_date."""
    if task.start_datetime is not None:
        dt = task.start_datetime
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    if task.start_date is not None:
        return datetime.combine(task.start_date, datetime.min.time(), tzinfo=timezone.utc)
    return None


def _sort_tasks_inizio_proximity(tasks: Iterable[Task]) -> List[Task]:
    """
    Table order:
    1) Manual drag-drop order (`task_order`) has highest priority.
    2) Non-done tasks first, then done (legacy behavior kept).
    3) Time buckets use Europe/Rome calendar day:
       - Today first (not considered past, even if earlier than current time).
       - Future next (nearest first).
       - Past last (most recent first).
    4) If Inizio is missing, fallback to created_at timestamp.
    """
    now = datetime.now(timezone.utc)
    rome_today = now.astimezone(_ROME_TZ).date()
    seq = list(tasks)

    def normalize_dt(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt

    def sort_anchor(t: Task) -> datetime:
        return normalize_dt(_effective_task_start(t)) or normalize_dt(t.created_at) or now

    def key(t: Task) -> tuple:
        # Keep user drag/drop ordering above all automatic rules.
        manual_rank = t.task_order if t.task_order is not None else 0
        done_last = 1 if _normalize_task_status(t.status) == "done" else 0
        eff = sort_anchor(t)
        eff_rome = eff.astimezone(_ROME_TZ)
        eff_day = eff_rome.date()

        if eff_day == rome_today:
            # Current day is always prioritized over future/past buckets.
            return (manual_rank, done_last, 0, -eff.timestamp(), str(t.id))
        if eff_day > rome_today:
            return (manual_rank, done_last, 1, eff.timestamp(), str(t.id))
        return (manual_rank, done_last, 2, -eff.timestamp(), str(t.id))

    return sorted(seq, key=key)


def _normalize_task_status(status: Optional[str]) -> str:
    return (status or "todo").lower().replace(" ", "_")


def _coerce_task_status(status: Optional[str]) -> str:
    """API accepts only todo | in_progress | done; legacy values are mapped."""
    n = _normalize_task_status(status)
    if n == "in_progress_today":
        return "in_progress"
    if n == "blocked":
        return "todo"
    if n in _ALLOWED_TASK_STATUSES:
        return n
    return "todo"


def _utc_today() -> date:
    return datetime.now(timezone.utc).date()


async def _ensure_phase_access(db: AsyncSession, phase_id: UUID, user: User) -> Phase:
    phase = await db.get(Phase, phase_id)
    if not phase:
        raise HTTPException(status_code=404, detail="Phase not found")
    await fetch_accessible_project(db, phase.project_id, user)
    return phase


# === Pydantic schemas ===

class PhaseBase(BaseModel):
    name: str
    phase_order: Optional[int] = 0


class PhaseCreate(PhaseBase):
    project_id: UUID


class PhaseUpdate(BaseModel):
    name: Optional[str] = None
    phase_order: Optional[int] = None


class PhaseResponse(BaseModel):
    id: UUID
    project_id: UUID
    name: str
    phase_order: int
    progress: Optional[float] = None

    class Config:
        from_attributes = True


class TaskBase(BaseModel):
    name: Optional[str] = None
    task_order: Optional[int] = 0
    status: Optional[str] = "todo"
    note: Optional[str] = None
    assigned_to: Optional[UUID] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    start_datetime: Optional[datetime] = None
    due_datetime: Optional[datetime] = None
    """When true on create, create/sync political calendar rows for Scadenza (same as former auto-behaviour)."""
    sync_deadline_calendar: bool = False


class TaskCreate(TaskBase):
    phase_id: UUID


class TaskAppointmentLinkBody(BaseModel):
    appointment_ids: List[UUID]


class TaskUpdate(BaseModel):
    name: Optional[str] = None
    task_order: Optional[int] = None
    status: Optional[str] = None
    note: Optional[str] = None
    assigned_to: Optional[UUID] = None
    durata_consuntivo: Optional[int] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    start_datetime: Optional[datetime] = None
    due_datetime: Optional[datetime] = None
    """True = push Scadenza to political calendar now. Omitted = only sync if task already has agenda rows."""
    sync_deadline_calendar: Optional[bool] = None


class TaskResponse(BaseModel):
    id: UUID
    phase_id: UUID
    name: Optional[str]
    task_order: int
    status: str
    note: Optional[str] = None
    assigned_to: Optional[UUID] = None
    assigned_to_display_name: Optional[str] = None
    durata: Optional[int] = None  # hours between anchor and due_datetime (planned span)
    durata_consuntivo: Optional[int] = None  # hours from anchor to completed_at or now (actual span)
    start_date: Optional[date]
    end_date: Optional[date]
    start_datetime: Optional[datetime] = None
    due_datetime: Optional[datetime] = None
    created_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    linked_meeting_count: int = 0
    linked_political_appointment_count: int = 0
    deadline_on_agenda: bool = False

    class Config:
        from_attributes = True


class TaskActivityResponse(BaseModel):
    id: UUID
    task_id: UUID
    user_id: Optional[UUID]
    user_name: Optional[str] = None
    activity_type: str
    field_name: Optional[str] = None
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    content: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class CommentCreate(BaseModel):
    content: str


class ProjectBase(BaseModel):
    name: str
    owner_id: Optional[UUID] = None
    description: Optional[str] = None


class ProjectCreate(ProjectBase):
    pass


class ProjectUpdate(BaseModel):
    name: Optional[str] = None
    owner_id: Optional[UUID] = None
    description: Optional[str] = None
    project_order: Optional[int] = None


class ProjectResponse(BaseModel):
    id: UUID
    name: str
    owner_id: Optional[UUID]
    owner_name: Optional[str] = None
    description: Optional[str]
    project_order: int = 0
    progress: Optional[float] = None

    class Config:
        from_attributes = True


class ReorderIdsBody(BaseModel):
    """Project, phase, or task IDs in desired display order (index 0 = first)."""
    ordered_ids: List[UUID]


# === Helper: compute phase progress from tasks ===
def _status_to_progress(status: Optional[str]) -> float:
    normalized = _coerce_task_status(status)
    return {"todo": 0.0, "in_progress": 50.0, "done": 100.0}.get(normalized, 0.0)


async def _phase_progress(db: AsyncSession, phase_id: UUID) -> float:
    result = await db.execute(select(Task.status).where(Task.phase_id == phase_id))
    statuses = result.scalars().all()
    if not statuses:
        return 0.0
    return sum(_status_to_progress(s) for s in statuses) / len(statuses)


# === Helper: compute project progress from phases ===
async def _project_progress(db: AsyncSession, project_id: UUID) -> float:
    phases_result = await db.execute(select(Phase.id).where(Phase.project_id == project_id))
    phase_ids = [r[0] for r in phases_result.fetchall()]
    if not phase_ids:
        return 0.0
    total = 0.0
    for pid in phase_ids:
        total += await _phase_progress(db, pid)
    return total / len(phase_ids) if phase_ids else 0.0


# === Projects ===

@router.get("/projects", response_model=List[ProjectResponse])
async def list_projects(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List projects owned by the current user."""
    result = await db.execute(
        select(Project, User.full_name)
        .outerjoin(User, Project.owner_id == User.id)
        .where(project_accessible_filter(current_user.id))
        .order_by(Project.project_order.asc(), Project.created_at.desc())
    )
    rows = result.fetchall()
    out = []
    for proj, owner_name in rows:
        prog = await _project_progress(db, proj.id)
        out.append(ProjectResponse(
            id=proj.id,
            name=proj.name,
            owner_id=proj.owner_id,
            owner_name=owner_name,
            description=proj.description,
            project_order=getattr(proj, "project_order", 0) or 0,
            progress=round(prog, 1)
        ))
    return out


@router.post("/projects", response_model=ProjectResponse)
async def create_project(
    data: ProjectCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    min_o = (
        await db.execute(
            select(func.min(Project.project_order)).where(project_accessible_filter(current_user.id))
        )
    ).scalar()
    new_order = (min_o - 1) if min_o is not None else 0
    proj = Project(
        name=data.name,
        owner_id=current_user.id,
        description=data.description,
        created_by=current_user.id,
        project_order=new_order,
    )
    db.add(proj)
    await db.flush()
    await db.refresh(proj)
    # AI/heuristic news categories + rank from shared daily cache (no RapidAPI spam).
    # Must be awaited — otherwise the coroutine never runs and categories stay empty.
    await seed_project_news_on_create(proj.id)
    owner_name = None
    if proj.owner_id:
        u = await db.get(User, proj.owner_id)
        owner_name = u.full_name if u else None
    return ProjectResponse(
        id=proj.id,
        name=proj.name,
        owner_id=proj.owner_id,
        owner_name=owner_name,
        description=proj.description,
        project_order=getattr(proj, "project_order", 0) or 0,
        progress=0.0
    )


@router.put("/projects/reorder", response_model=List[ProjectResponse])
async def reorder_projects(
    data: ReorderIdsBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Set display order for all projects. `ordered_ids` is left-to-right order."""
    seen = set()
    for i, pid in enumerate(data.ordered_ids):
        if pid in seen:
            continue
        seen.add(pid)
        proj = await fetch_accessible_project(db, pid, current_user)
        proj.project_order = i
    await db.flush()
    result = await db.execute(
        select(Project, User.full_name)
        .outerjoin(User, Project.owner_id == User.id)
        .where(project_accessible_filter(current_user.id))
        .order_by(Project.project_order.asc(), Project.created_at.desc())
    )
    rows = result.fetchall()
    out = []
    for proj, owner_name in rows:
        prog = await _project_progress(db, proj.id)
        out.append(ProjectResponse(
            id=proj.id,
            name=proj.name,
            owner_id=proj.owner_id,
            owner_name=owner_name,
            description=proj.description,
            project_order=getattr(proj, "project_order", 0) or 0,
            progress=round(prog, 1)
        ))
    return out


@router.get("/projects/{project_id}", response_model=ProjectResponse)
async def get_project(
    project_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    proj = await fetch_accessible_project(db, project_id, current_user)
    owner_name = None
    if proj.owner_id:
        u = await db.get(User, proj.owner_id)
        owner_name = u.full_name if u else None
    prog = await _project_progress(db, proj.id)
    return ProjectResponse(
        id=proj.id,
        name=proj.name,
        owner_id=proj.owner_id,
        owner_name=owner_name,
        description=proj.description,
        project_order=proj.project_order or 0,
        progress=round(prog, 1)
    )


@router.put("/projects/{project_id}", response_model=ProjectResponse)
async def update_project(
    project_id: UUID,
    data: ProjectUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    proj = await fetch_accessible_project(db, project_id, current_user)
    context_changed = False
    if data.name is not None and data.name != proj.name:
        proj.name = data.name
        context_changed = True
    if data.owner_id is not None:
        proj.owner_id = data.owner_id
    if data.description is not None and data.description != proj.description:
        proj.description = data.description
        context_changed = True
    if data.project_order is not None:
        proj.project_order = data.project_order
    await db.flush()
    await db.refresh(proj)
    # Title/description change → re-suggest news categories + re-rank shared cache.
    if context_changed:
        await resuggest_project_news_categories(db, project_id)
    owner_name = None
    if proj.owner_id:
        u = await db.get(User, proj.owner_id)
        owner_name = u.full_name if u else None
    prog = await _project_progress(db, proj.id)
    return ProjectResponse(
        id=proj.id,
        name=proj.name,
        owner_id=proj.owner_id,
        owner_name=owner_name,
        description=proj.description,
        project_order=proj.project_order or 0,
        progress=round(prog, 1)
    )


@router.delete("/projects/{project_id}", status_code=204)
async def delete_project(
    project_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    proj = await fetch_accessible_project(db, project_id, current_user)
    # Explicit cleanup; FK ON DELETE CASCADE also removes these rows.
    await cleanup_project_news(db, project_id)
    await db.delete(proj)
    return None


# === Phases ===

@router.get("/projects/{project_id}/phases", response_model=List[PhaseResponse])
async def list_phases(
    project_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await fetch_accessible_project(db, project_id, current_user)
    result = await db.execute(
        select(Phase).where(Phase.project_id == project_id).order_by(Phase.phase_order, Phase.created_at)
    )
    phases = result.scalars().all()
    out = []
    for p in phases:
        prog = await _phase_progress(db, p.id)
        out.append(PhaseResponse(
            id=p.id,
            project_id=p.project_id,
            name=p.name,
            phase_order=p.phase_order,
            progress=round(prog, 1)
        ))
    return out


@router.put("/projects/{project_id}/phases/reorder", response_model=List[PhaseResponse])
async def reorder_phases(
    project_id: UUID,
    data: ReorderIdsBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await fetch_accessible_project(db, project_id, current_user)
    seen = set()
    for i, phid in enumerate(data.ordered_ids):
        if phid in seen:
            continue
        seen.add(phid)
        ph = await db.get(Phase, phid)
        if ph and ph.project_id == project_id:
            ph.phase_order = i
    await db.flush()
    result = await db.execute(
        select(Phase).where(Phase.project_id == project_id).order_by(Phase.phase_order, Phase.created_at)
    )
    phases = result.scalars().all()
    out = []
    for p in phases:
        prog = await _phase_progress(db, p.id)
        out.append(PhaseResponse(
            id=p.id,
            project_id=p.project_id,
            name=p.name,
            phase_order=p.phase_order,
            progress=round(prog, 1)
        ))
    return out


@router.post("/projects/{project_id}/phases", response_model=PhaseResponse)
async def create_phase(
    project_id: UUID,
    data: PhaseBase,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await fetch_accessible_project(db, project_id, current_user)
    phase = Phase(
        project_id=project_id,
        name=data.name,
        phase_order=data.phase_order or 0
    )
    db.add(phase)
    await db.flush()
    await db.refresh(phase)
    return PhaseResponse(
        id=phase.id,
        project_id=phase.project_id,
        name=phase.name,
        phase_order=phase.phase_order,
        progress=0.0
    )


@router.put("/phases/{phase_id}", response_model=PhaseResponse)
async def update_phase(
    phase_id: UUID,
    data: PhaseUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    phase = await _ensure_phase_access(db, phase_id, current_user)
    if data.name is not None:
        phase.name = data.name
    if data.phase_order is not None:
        phase.phase_order = data.phase_order
    await db.flush()
    await db.refresh(phase)
    prog = await _phase_progress(db, phase.id)
    return PhaseResponse(
        id=phase.id,
        project_id=phase.project_id,
        name=phase.name,
        phase_order=phase.phase_order,
        progress=round(prog, 1)
    )


@router.delete("/phases/{phase_id}", status_code=204)
async def delete_phase(
    phase_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    phase = await _ensure_phase_access(db, phase_id, current_user)
    await db.delete(phase)
    return None


# === Tasks ===

def _hours_between(start: datetime, end: datetime) -> Optional[int]:
    if not start or not end:
        return None
    try:
        delta = end - start
        return max(0, int(delta.total_seconds() // 3600))
    except Exception:
        return None


def _contact_assignee_label(c: Contact) -> str:
    name = " ".join(p for p in (c.first_name, c.last_name) if p).strip()
    if name:
        return name
    if c.email:
        return c.email
    if c.phone:
        return c.phone
    return "Contatto"


async def _default_task_assignee_contact_id(db: AsyncSession, user: User) -> Optional[UUID]:
    """
    Responsabile default for new tasks: CRM contact whose email matches the
    authenticated user's login email (trimmed, case-insensitive).
    """
    if not user.email:
        return None
    normalized = str(user.email).strip().lower()
    if not normalized:
        return None
    result = await db.execute(
        select(Contact.id)
        .where(contact_accessible_filter(user.id))
        .where(Contact.email.isnot(None))
        .where(func.lower(func.trim(Contact.email)) == normalized)
        .order_by(Contact.updated_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _assignee_display_map(db: AsyncSession, tasks: List[Task]) -> Dict[UUID, str]:
    ids = {t.assigned_to for t in tasks if t.assigned_to}
    if not ids:
        return {}
    result = await db.execute(select(Contact).where(Contact.id.in_(ids)))
    out: Dict[UUID, str] = {}
    for c in result.scalars().all():
        out[c.id] = _contact_assignee_label(c)
    return out


def _task_time_anchor(t: Task) -> Optional[datetime]:
    """Prefer start_datetime, then start_date, then created_at."""
    if t.start_datetime:
        dt = t.start_datetime
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt
    if t.start_date:
        return datetime.combine(t.start_date, datetime.min.time(), tzinfo=timezone.utc)
    return t.created_at


async def _task_to_response(
    db: AsyncSession,
    t: Task,
    *,
    linked_meeting_count: Optional[int] = None,
    linked_political_appointment_count: Optional[int] = None,
    assignee_display_by_id: Optional[Dict[UUID, str]] = None,
) -> TaskResponse:
    from app.services.appointment_task_links import (
        count_political_appointment_links_for_task,
        count_task_linked_meetings,
    )

    anchor = _task_time_anchor(t)
    due = t.due_datetime
    completed = t.completed_at
    now = datetime.now(timezone.utc)

    durata = None
    if anchor and due:
        durata = _hours_between(anchor, due)

    durata_consuntivo = None
    if anchor:
        end_ref = completed if completed else now
        durata_consuntivo = _hours_between(anchor, end_ref)

    n_pc = linked_political_appointment_count
    if n_pc is None:
        n_pc = await count_political_appointment_links_for_task(db, t.id)

    n_meet = linked_meeting_count
    if n_meet is None:
        n_meet = await count_task_linked_meetings(db, t.id)

    managed = t.deadline_calendar_appointment_ids or []
    assigned_name = None
    if t.assigned_to:
        if assignee_display_by_id is not None and t.assigned_to in assignee_display_by_id:
            assigned_name = assignee_display_by_id[t.assigned_to]
        else:
            ac = await db.get(Contact, t.assigned_to)
            assigned_name = _contact_assignee_label(ac) if ac else None
    return TaskResponse(
        id=t.id,
        phase_id=t.phase_id,
        name=t.name,
        task_order=t.task_order or 0,
        status=t.status or "todo",
        note=t.note,
        assigned_to=t.assigned_to,
        assigned_to_display_name=assigned_name,
        durata=durata,
        durata_consuntivo=durata_consuntivo,
        start_date=t.start_date,
        end_date=t.end_date,
        start_datetime=t.start_datetime,
        due_datetime=t.due_datetime,
        created_at=t.created_at,
        completed_at=t.completed_at,
        linked_meeting_count=n_meet,
        linked_political_appointment_count=n_pc,
        deadline_on_agenda=len(managed) > 0,
    )


async def _log_task_activity(
    db: AsyncSession,
    task_id: UUID,
    user_id: UUID,
    activity_type: str,
    field_name: Optional[str] = None,
    old_value: Optional[str] = None,
    new_value: Optional[str] = None,
    content: Optional[str] = None,
):
    act = TaskActivity(
        task_id=task_id,
        user_id=user_id,
        activity_type=activity_type,
        field_name=field_name,
        old_value=old_value,
        new_value=new_value,
        content=content,
    )
    db.add(act)


@router.get("/phases/{phase_id}/tasks/stats")
async def get_phase_task_stats(
    phase_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """Counts-only aggregation for KPI cards — use this instead of fetching full task
    rows just to display totals/done/overdue for a phase you're not viewing in detail."""
    await _ensure_phase_access(db, phase_id, current_user)
    now = datetime.now(timezone.utc)
    row = (
        await db.execute(
            select(
                func.count(Task.id),
                func.count(Task.id).filter(Task.status == "done"),
                func.count(Task.id).filter(Task.status == "in_progress"),
                func.count(Task.id).filter(
                    Task.status != "done", Task.due_datetime.isnot(None), Task.due_datetime < now
                ),
            ).where(Task.phase_id == phase_id)
        )
    ).one()
    total, done, in_progress, overdue = row
    return {
        "phase_id": str(phase_id),
        "total": total,
        "done": done,
        "in_progress": in_progress,
        "todo": total - done - in_progress,
        "overdue": overdue,
    }


@router.get("/phases/{phase_id}/tasks", response_model=List[TaskResponse])
async def list_tasks(
    phase_id: UUID,
    search: Optional[str] = Query(None, description="Search in name and comments"),
    created_from: Optional[date] = Query(None, description="Filter tasks created on or after this date"),
    created_to: Optional[date] = Query(None, description="Filter tasks created on or before this date"),
    expiration_from: Optional[date] = Query(None, description="Filter tasks with due_datetime on or after this date"),
    expiration_to: Optional[date] = Query(None, description="Filter tasks with due_datetime on or before this date"),
    status: Optional[str] = Query(None, description="Filter by status (todo, in_progress, done)"),
    skip: int = 0,
    limit: int = Query(500, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await _ensure_phase_access(db, phase_id, current_user)
    stmt = select(Task).where(Task.phase_id == phase_id)
    if created_from is not None:
        stmt = stmt.where(Task.created_at >= datetime.combine(created_from, datetime.min.time()))
    if created_to is not None:
        stmt = stmt.where(Task.created_at < datetime.combine(created_to, datetime.min.time()) + timedelta(days=1))
    if expiration_from is not None:
        stmt = stmt.where(Task.due_datetime >= datetime.combine(expiration_from, datetime.min.time()))
    if expiration_to is not None:
        stmt = stmt.where(Task.due_datetime < datetime.combine(expiration_to, datetime.min.time()) + timedelta(days=1))
    if status:
        stmt = stmt.where(Task.status == status.lower().replace(" ", "_"))
    if search and search.strip():
        q = f"%{search.strip()}%"
        comment_match = exists().where(
            and_(
                TaskActivity.task_id == Task.id,
                TaskActivity.activity_type == "comment",
                TaskActivity.content.ilike(q)
            )
        )
        stmt = stmt.where(or_(Task.name.ilike(q), comment_match))
    stmt = stmt.order_by(*_task_list_db_preorder())
    result = await db.execute(stmt)
    tasks = _sort_tasks_inizio_proximity(result.scalars().all())
    # Proximity sort needs the full phase result set to order correctly, so pagination is
    # applied after sorting rather than at the SQL level — this still bounds the (expensive)
    # per-task enrichment below and the response payload for large phases.
    tasks = tasks[skip: skip + limit]
    from app.services.appointment_task_links import (
        meeting_counts_for_tasks,
        political_appointment_link_counts_for_tasks,
    )

    ids = [t.id for t in tasks]
    pc = await political_appointment_link_counts_for_tasks(db, ids) if ids else {}
    mc = await meeting_counts_for_tasks(db, ids) if ids else {}
    assignee_map = await _assignee_display_map(db, tasks)
    return [
        await _task_to_response(
            db,
            t,
            linked_meeting_count=mc.get(t.id, 0),
            linked_political_appointment_count=pc.get(t.id, 0),
            assignee_display_by_id=assignee_map,
        )
        for t in tasks
    ]


@router.put("/phases/{phase_id}/tasks/reorder", response_model=List[TaskResponse])
async def reorder_tasks(
    phase_id: UUID,
    data: ReorderIdsBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    await _ensure_phase_access(db, phase_id, current_user)
    seen = set()
    for i, tid in enumerate(data.ordered_ids):
        if tid in seen:
            continue
        seen.add(tid)
        task = await db.get(Task, tid)
        if task and task.phase_id == phase_id:
            task.task_order = i
    await db.flush()
    stmt = select(Task).where(Task.phase_id == phase_id).order_by(*_task_list_db_preorder())
    result = await db.execute(stmt)
    tasks = _sort_tasks_inizio_proximity(result.scalars().all())
    from app.services.appointment_task_links import (
        meeting_counts_for_tasks,
        political_appointment_link_counts_for_tasks,
    )

    ids = [t.id for t in tasks]
    pc = await political_appointment_link_counts_for_tasks(db, ids) if ids else {}
    mc = await meeting_counts_for_tasks(db, ids) if ids else {}
    assignee_map = await _assignee_display_map(db, tasks)
    return [
        await _task_to_response(
            db,
            t,
            linked_meeting_count=mc.get(t.id, 0),
            linked_political_appointment_count=pc.get(t.id, 0),
            assignee_display_by_id=assignee_map,
        )
        for t in tasks
    ]


@router.get("/phases/{phase_id}/tasks/{task_id}", response_model=TaskResponse)
async def get_task_for_phase(
    phase_id: UUID,
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Same payload as GET /tasks/{task_id}, nested under phase (matches list URL prefix)."""
    task = await fetch_accessible_task(db, task_id, current_user)
    if task.phase_id != phase_id:
        raise HTTPException(status_code=404, detail="Task not found")
    return await _task_to_response(db, task)


@router.get("/phases/{phase_id}/tasks/{task_id}/appointments")
async def get_task_linked_appointments_for_phase(
    phase_id: UUID,
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    from app.services.appointment_task_links import linked_appointments_payload

    task = await fetch_accessible_task(db, task_id, current_user)
    if task.phase_id != phase_id:
        raise HTTPException(status_code=404, detail="Task not found")
    return await linked_appointments_payload(db, task_id)


@router.get("/phases/{phase_id}/tasks/{task_id}/activity", response_model=List[TaskActivityResponse])
async def get_task_activity_for_phase(
    phase_id: UUID,
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    task = await fetch_accessible_task(db, task_id, current_user)
    if task.phase_id != phase_id:
        raise HTTPException(status_code=404, detail="Task not found")
    result = await db.execute(
        select(TaskActivity).where(TaskActivity.task_id == task_id).order_by(TaskActivity.created_at.desc())
    )
    activities = result.scalars().all()
    out = []
    for a in activities:
        user_name = None
        if a.user_id:
            u = await db.get(User, a.user_id)
            user_name = u.full_name if u else None
        out.append(TaskActivityResponse(
            id=a.id,
            task_id=a.task_id,
            user_id=a.user_id,
            user_name=user_name,
            activity_type=a.activity_type,
            field_name=a.field_name,
            old_value=a.old_value,
            new_value=a.new_value,
            content=a.content,
            created_at=a.created_at
        ))
    return out


@router.post("/phases/{phase_id}/tasks", response_model=TaskResponse)
async def create_task(
    phase_id: UUID,
    data: TaskBase,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await _ensure_phase_access(db, phase_id, current_user)
    initial_status = _coerce_task_status(data.status)
    today = _utc_today()
    start_date = data.start_date
    end_date = data.end_date
    completed_at = None
    if initial_status == "done":
        if end_date is None:
            end_date = today
        completed_at = datetime.now(timezone.utc)

    assigned_to = data.assigned_to
    if assigned_to is None:
        assigned_to = await _default_task_assignee_contact_id(db, current_user)

    task = Task(
        phase_id=phase_id,
        name=data.name or "",
        task_order=data.task_order or 0,
        status=initial_status,
        note=data.note,
        assigned_to=assigned_to,
        start_date=start_date,
        end_date=end_date,
        start_datetime=data.start_datetime,
        due_datetime=data.due_datetime,
        completed_at=completed_at,
        created_by=current_user.id
    )
    db.add(task)
    await db.flush()
    await _log_task_activity(db, task.id, current_user.id, "created")
    if getattr(data, "sync_deadline_calendar", False):
        await sync_task_deadline_calendar(db, task, current_user.id)
        await db.flush()
    await db.refresh(task)
    return await _task_to_response(db, task)


@router.get("/tasks/search")
async def search_tasks_for_appointment_link(
    q: str = Query(..., min_length=1),
    limit: int = Query(40, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Search tasks by name (for linking to appointments)."""
    qpat = f"%{q.strip()}%"
    stmt = (
        select(Task, Phase.name, Project.name)
        .join(Phase, Task.phase_id == Phase.id)
        .join(Project, Phase.project_id == Project.id)
        .where(Task.name.ilike(qpat))
        .where(project_accessible_filter(current_user.id))
        .order_by(Project.name, Phase.name, Task.name)
        .limit(limit)
    )
    result = await db.execute(stmt)
    return [
        {
            "id": str(t.id),
            "name": t.name,
            "phase_id": str(t.phase_id),
            "phase_name": pn,
            "project_name": prn,
        }
        for t, pn, prn in result.all()
    ]


@router.get("/tasks/{task_id}/appointments")
async def get_task_linked_appointments(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    from app.services.appointment_task_links import linked_appointments_payload

    await fetch_accessible_task(db, task_id, current_user)
    return await linked_appointments_payload(db, task_id)


@router.put("/tasks/{task_id}/appointments")
async def put_task_linked_appointments(
    task_id: UUID,
    body: TaskAppointmentLinkBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    from app.services.appointment_task_links import linked_appointments_payload, set_task_appointment_links

    await fetch_accessible_task(db, task_id, current_user)
    await set_task_appointment_links(db, task_id, body.appointment_ids, current_user.id)
    return await linked_appointments_payload(db, task_id)


@router.get("/tasks/{task_id}/activity", response_model=List[TaskActivityResponse])
async def get_task_activity(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await fetch_accessible_task(db, task_id, current_user)
    result = await db.execute(
        select(TaskActivity).where(TaskActivity.task_id == task_id).order_by(TaskActivity.created_at.desc())
    )
    activities = result.scalars().all()
    out = []
    for a in activities:
        user_name = None
        if a.user_id:
            u = await db.get(User, a.user_id)
            user_name = u.full_name if u else None
        out.append(TaskActivityResponse(
            id=a.id,
            task_id=a.task_id,
            user_id=a.user_id,
            user_name=user_name,
            activity_type=a.activity_type,
            field_name=a.field_name,
            old_value=a.old_value,
            new_value=a.new_value,
            content=a.content,
            created_at=a.created_at
        ))
    return out


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    task = await fetch_accessible_task(db, task_id, current_user)
    return await _task_to_response(db, task)


@router.post("/tasks/{task_id}/comments")
async def add_task_comment(
    task_id: UUID,
    data: CommentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    await fetch_accessible_task(db, task_id, current_user)
    await _log_task_activity(db, task_id, current_user.id, "comment", content=data.content)
    await db.flush()
    return {"ok": True}


@router.put("/tasks/{task_id}", response_model=TaskResponse)
async def update_task(
    task_id: UUID,
    data: TaskUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    task = await fetch_accessible_task(db, task_id, current_user)
    update_data = data.dict(exclude_unset=True)
    sync_flag = update_data.pop("sync_deadline_calendar", None)
    sync_requested = sync_flag is True
    had_managed_before = bool(task.deadline_calendar_appointment_ids)
    if "name" in update_data and update_data["name"] != task.name:
        await _log_task_activity(db, task_id, current_user.id, "updated", "name", task.name, update_data["name"])
        task.name = update_data["name"]
    if "task_order" in update_data:
        task.task_order = update_data["task_order"]
    if "status" in update_data:
        old_status = _coerce_task_status(task.status)
        new_status = _coerce_task_status(update_data["status"])
        if new_status != old_status:
            await _log_task_activity(db, task_id, current_user.id, "updated", "status", task.status, new_status)
            task.status = new_status
            today = _utc_today()
            if new_status == "done" and not task.completed_at:
                task.completed_at = datetime.now(timezone.utc)
            elif new_status != "done":
                task.completed_at = None
            # Data fine: auto when marking done; clear when leaving done
            if new_status == "done":
                task.end_date = today
            elif old_status == "done":
                task.end_date = None
    if "note" in update_data and update_data["note"] != task.note:
        await _log_task_activity(db, task_id, current_user.id, "updated", "note", task.note, update_data["note"])
        task.note = update_data["note"]
    if "assigned_to" in update_data:
        new_aid = update_data["assigned_to"]
        if new_aid != task.assigned_to:
            old_s = str(task.assigned_to) if task.assigned_to else None
            new_s = str(new_aid) if new_aid else None
            await _log_task_activity(db, task_id, current_user.id, "updated", "assigned_to", old_s, new_s)
            task.assigned_to = new_aid
    if "durata_consuntivo" in update_data and update_data["durata_consuntivo"] is not None:
        anchor = _task_time_anchor(task)
        if not anchor:
            anchor = datetime.now(timezone.utc)
        days = max(0, int(update_data["durata_consuntivo"]))
        task.completed_at = anchor + timedelta(days=days)
        if _coerce_task_status(task.status) != "done":
            task.status = "done"
        await _log_task_activity(
            db,
            task_id,
            current_user.id,
            "updated",
            "durata_consuntivo",
            None,
            str(days),
        )
    if "start_date" in update_data and update_data["start_date"] != task.start_date:
        old_sd = str(task.start_date) if task.start_date else None
        new_sd = str(update_data["start_date"]) if update_data["start_date"] else None
        await _log_task_activity(db, task_id, current_user.id, "updated", "start_date", old_sd, new_sd)
        task.start_date = update_data["start_date"]
    if "end_date" in update_data and update_data["end_date"] != task.end_date:
        old_ed = str(task.end_date) if task.end_date else None
        new_ed = str(update_data["end_date"]) if update_data["end_date"] else None
        await _log_task_activity(db, task_id, current_user.id, "updated", "end_date", old_ed, new_ed)
        task.end_date = update_data["end_date"]
    if "due_datetime" in update_data and update_data["due_datetime"] != task.due_datetime:
        old_val = task.due_datetime.isoformat() if task.due_datetime else None
        new_val = update_data["due_datetime"].isoformat() if update_data["due_datetime"] else None
        await _log_task_activity(db, task_id, current_user.id, "updated", "due_datetime", old_val, new_val)
        task.due_datetime = update_data["due_datetime"]
    if "start_datetime" in update_data and update_data["start_datetime"] != task.start_datetime:
        old_val = task.start_datetime.isoformat() if task.start_datetime else None
        new_val = update_data["start_datetime"].isoformat() if update_data["start_datetime"] else None
        await _log_task_activity(db, task_id, current_user.id, "updated", "start_datetime", old_val, new_val)
        task.start_datetime = update_data["start_datetime"]
    await db.flush()
    relevant = {"due_datetime", "start_datetime", "name"} & set(update_data.keys())
    need_deadline_sync = sync_requested or (had_managed_before and bool(relevant))
    if need_deadline_sync:
        await sync_task_deadline_calendar(db, task, current_user.id)
        await db.flush()
    await db.refresh(task)
    return await _task_to_response(db, task)


@router.delete("/tasks/{task_id}", status_code=204)
async def delete_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    task = await fetch_accessible_task(db, task_id, current_user)
    await delete_task_deadline_calendar_if_any(db, task, current_user.id)
    await db.delete(task)
    return None


# === Users list (for responsible dropdown) ===

@router.get("/users", response_model=List[dict])
async def list_users_for_assign(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token)
):
    """List users for task assignment dropdown (only users with a name)"""
    result = await db.execute(
        select(User.id, User.full_name, User.email)
        .where(User.is_active == True)
        .where(User.full_name.isnot(None))
        .where(User.full_name != "")
        .order_by(User.full_name)
    )
    rows = result.fetchall()
    return [{"id": str(r[0]), "full_name": r[1], "email": r[2]} for r in rows]
