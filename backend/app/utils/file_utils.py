"""
File utility functions
"""

import os
import aiofiles
from pathlib import Path
from typing import Optional
from app.core.config import settings

async def save_uploaded_file(
    file_content: bytes,
    filename: str,
    subdirectory: str,
    entity_id: Optional[str] = None
) -> str:
    """Save uploaded file and return file path"""
    if entity_id:
        upload_dir = Path(settings.UPLOAD_DIR) / subdirectory / entity_id
    else:
        upload_dir = Path(settings.UPLOAD_DIR) / subdirectory
    
    upload_dir.mkdir(parents=True, exist_ok=True)
    
    file_path = upload_dir / filename
    
    async with aiofiles.open(file_path, 'wb') as f:
        await f.write(file_content)
    
    return str(file_path)

async def delete_file(file_path: str) -> bool:
    """Delete a file"""
    try:
        if os.path.exists(file_path):
            os.remove(file_path)
            return True
        return False
    except Exception:
        return False




