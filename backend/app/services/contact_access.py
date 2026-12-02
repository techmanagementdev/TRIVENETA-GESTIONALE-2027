"""
Per-account contact visibility for the political CRM.

Rule: a user sees only contacts where created_by = their user id.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.contact import Contact
from app.models.user import User

# Used by the one-time SQL migration to seed copies for existing users
SEED_CONTACT_NAME_PAIRS: tuple[tuple[str, str], ...] = (
    ("luca", "bazzanella"),
    ("sintija", "birgele"),
    ("alessandro", "sterni"),
)


def contact_accessible_filter(user_id: UUID):
    """SQLAlchemy filter: contacts owned by the given user."""
    return Contact.created_by == user_id


def import_dedupe_scope_filter(user_id: UUID):
    """Import dedupe only against the caller's own contacts."""
    return Contact.created_by == user_id


def user_can_read_contact(contact: Contact, user: User) -> bool:
    if user.is_superuser:
        return True
    return contact.created_by == user.id


def user_can_write_contact(contact: Contact, user: User) -> bool:
    if user.is_superuser:
        return True
    return contact.created_by == user.id


async def fetch_accessible_contact(
    db: AsyncSession,
    contact_id: UUID,
    user: User,
) -> Contact:
    result = await db.execute(
        select(Contact).where(Contact.id == contact_id, contact_accessible_filter(user.id))
    )
    contact = result.scalar_one_or_none()
    if not contact:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Contact not found")
    return contact


def assert_contact_writable(contact: Contact, user: User) -> None:
    if not user_can_write_contact(contact, user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Non autorizzato a modificare questo contatto",
        )
