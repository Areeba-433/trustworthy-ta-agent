from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.models.course_resource import ResourceFileType, ResourceStatus


class ResourceOut(BaseModel):
    """What the course's teacher sees about a resource. No storage path."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    course_id: UUID
    original_name: str
    file_type: ResourceFileType
    size_bytes: int
    status: ResourceStatus
    status_message: Optional[str] = None
    chunk_count: Optional[int] = None
    created_at: datetime
    updated_at: datetime


class StudentResourceOut(BaseModel):
    """What an enrolled student sees: only READY files, no status details."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    original_name: str
    file_type: ResourceFileType
    size_bytes: int
    created_at: datetime