"""
Common Pydantic schemas
"""

from pydantic import BaseModel
from typing import Optional
from datetime import datetime
from uuid import UUID

class BaseResponse(BaseModel):
    id: UUID
    created_at: datetime
    updated_at: Optional[datetime] = None

class PaginatedResponse(BaseModel):
    items: list
    total: int
    page: int
    page_size: int
    pages: int




