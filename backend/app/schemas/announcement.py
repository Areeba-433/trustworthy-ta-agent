from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator


def _clean_text(v: Optional[str]) -> str:
    """Trim spaces; a title or message of only spaces is not allowed."""
    if v is None:
        raise ValueError("cannot be null")
    v = v.strip()
    if not v:
        raise ValueError("cannot be empty")
    return v


class AnnouncementCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    body: str = Field(..., min_length=1, max_length=10000)

    @field_validator("title", "body")
    @classmethod
    def validate_text(cls, v):
        return _clean_text(v)


class AnnouncementUpdate(BaseModel):
    """Only the fields sent are changed.

    notify_students=True emails the students again ("Updated: ..."), but only when
    the title or message really changed; by default an edit is quiet.
    """
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    body: Optional[str] = Field(None, min_length=1, max_length=10000)
    notify_students: bool = False

    @field_validator("title", "body")
    @classmethod
    def validate_text(cls, v):
        return _clean_text(v)


class AnnouncementOut(BaseModel):
    """What the course's teacher sees, including how the emails went."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    course_id: UUID
    title: str
    body: str
    emails_sent: int
    emails_failed: int
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def edited(self) -> bool:
        return self.updated_at > self.created_at


class StudentAnnouncementOut(BaseModel):
    """What an enrolled student sees: no email counts."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    body: str
    created_at: datetime
    updated_at: datetime

    @computed_field
    @property
    def edited(self) -> bool:
        """Shown as an "Edited" label, so students can tell the text changed."""
        return self.updated_at > self.created_at
