"""
Remove meeting rows and associated storage (Backblaze documents, audio).
Used by meetings DELETE and political appointment DELETE when the appointment was the last link to a meeting.
"""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.meeting import Meeting, MeetingDocument
from app.utils.document_upload import delete_document_from_backblaze
from app.utils.political_b2_storage import delete_political_object_key


async def purge_meeting_record(db: AsyncSession, meeting_id: UUID) -> bool:
    """
    Delete Backblaze meeting documents, audio object/file, then the Meeting row
    (DB cascades participants, document rows, analysis).

    Returns True if a meeting row existed and was removed.
    """
    result = await db.execute(select(Meeting).where(Meeting.id == meeting_id))
    meeting = result.scalar_one_or_none()
    if not meeting:
        return False

    documents_result = await db.execute(
        select(MeetingDocument).where(MeetingDocument.meeting_id == meeting_id)
    )
    documents = documents_result.scalars().all()
    for doc in documents:
        try:
            delete_document_from_backblaze(doc.file_path)
        except Exception as e:
            logging.error("Error deleting document from Backblaze: %s", e)

    if meeting.audio_file_path:
        try:
            if meeting.audio_file_path.startswith("b2:"):
                delete_political_object_key(meeting.audio_file_path[3:].lstrip("/"))
            elif os.path.isfile(meeting.audio_file_path):
                meeting_dir = os.path.dirname(meeting.audio_file_path)
                if os.path.exists(meeting_dir):
                    shutil.rmtree(meeting_dir)
        except Exception as e:
            logging.error("Error deleting meeting audio: %s", e)

    await db.delete(meeting)
    return True
