"""
Knowledge graph router — contact intelligence graph endpoints.
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import verify_token
from app.database import get_db
from app.models.user import User
from app.services.knowledge_graph_service import build_contact_graph, run_graph_intelligence
from app.services.contact_access import fetch_accessible_contact

router = APIRouter()


@router.get("/contacts/{contact_id}/knowledge-graph")
async def get_knowledge_graph(
    contact_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Return nodes + edges for the contact's full knowledge graph."""
    try:
        uid = UUID(contact_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid contact ID")
    await fetch_accessible_contact(db, uid, current_user)
    graph = await build_contact_graph(contact_id, db)
    if not graph["nodes"]:
        raise HTTPException(status_code=404, detail="Contact not found")
    return graph


@router.post("/contacts/{contact_id}/graph-intelligence")
async def get_graph_intelligence(
    contact_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(verify_token),
):
    """Run AI analysis on the contact graph and return strategic insights."""
    try:
        uid = UUID(contact_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid contact ID")
    contact = await fetch_accessible_contact(db, uid, current_user)
    from app.services.ai_usage import enforce_ai_budget, set_usage_context

    await enforce_ai_budget(db, current_user)
    set_usage_context(current_user.id, "knowledge_graph")
    name = " ".join(filter(None, [contact.first_name, contact.last_name])) or "Contatto"
    graph = await build_contact_graph(contact_id, db)
    result = await run_graph_intelligence(name, graph)
    if not result:
        return {"insights": [], "ai_available": False}
    return {**result, "ai_available": True}
