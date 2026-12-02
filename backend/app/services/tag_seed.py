"""
Per-account system tag seeding (engagement / leadership / influence / enneagram / psychometric).
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.tag import Tag

# (name, category, color, description) — same catalog as database/seed_tags.sql
SYSTEM_TAG_DEFS: tuple[tuple[str, str, str, str], ...] = (
    ("Engagement: Alto", "engagement", "#16a34a", "Livello di coinvolgimento alto (partecipazione, proattività, attenzione, impegno)"),
    ("Engagement: Medio", "engagement", "#f59e0b", "Livello di coinvolgimento medio"),
    ("Engagement: Basso", "engagement", "#ef4444", "Livello di coinvolgimento basso"),
    ("Leadership: Forte", "leadership", "#2563eb", "Leadership efficace: visione, decisione, empowerment, comunicazione"),
    ("Leadership: Sviluppo", "leadership", "#22c55e", "Leadership in crescita, necessita consolidamento in alcune aree"),
    ("Leadership: Limitata", "leadership", "#ef4444", "Leadership limitata, preferisce ruoli operativi o di supporto"),
    ("Influenza: Alta", "influence", "#7c3aed", "Elevata capacità di influenza: persuasione, rete, credibilità, autorità"),
    ("Influenza: Media", "influence", "#a855f7", "Influenza efficace in contesti noti, da rafforzare in nuovi ambienti"),
    ("Influenza: Bassa", "influence", "#d8b4fe", "Bassa influenza, preferisce seguire piuttosto che orientare"),
    ("Profilo Psicometrico", "psychometric", "#0ea5e9", "Il contatto dispone di uno o più profili psicometrici"),
    ("Enneagram: Tipo 1 – Riformatore", "enneagram", "#3b82f6", "Ricerca qualità, correttezza, autocontrollo"),
    ("Enneagram: Tipo 2 – Aiutante", "enneagram", "#22c55e", "Cura degli altri, bisogno di essere utile e amato"),
    ("Enneagram: Tipo 3 – Realizzatore", "enneagram", "#f59e0b", "Orientato al successo, immagine e performance"),
    ("Enneagram: Tipo 4 – Individualista", "enneagram", "#a855f7", "Autenticità, unicità, profondità emotiva"),
    ("Enneagram: Tipo 5 – Investigatore", "enneagram", "#06b6d4", "Analisi, autonomia, gestione delle energie"),
    ("Enneagram: Tipo 6 – Leale", "enneagram", "#10b981", "Sicurezza, responsabilità, valutazione dei rischi"),
    ("Enneagram: Tipo 7 – Entusiasta", "enneagram", "#ef4444", "Ottimismo, varietà, pianificazione di possibilità"),
    ("Enneagram: Tipo 8 – Leader", "enneagram", "#7c3aed", "Decisione, controllo, protezione del gruppo"),
    ("Enneagram: Tipo 9 – Pacificatore", "enneagram", "#64748b", "Armonia, mediazione, stabilità"),
)


async def ensure_system_tags_for_user(db: AsyncSession, user_id: UUID) -> int:
    """
    Insert missing system tags for this account. Returns number of tags created.
    Idempotent — safe to call on every political register / first tag list.
    """
    existing = await db.execute(
        select(Tag.name).where(Tag.created_by == user_id)
    )
    have = {row[0] for row in existing.all()}
    created = 0
    for name, category, color, description in SYSTEM_TAG_DEFS:
        if name in have:
            continue
        db.add(
            Tag(
                name=name,
                category=category,
                color=color,
                description=description,
                created_by=user_id,
            )
        )
        created += 1
    if created:
        await db.flush()
    return created
