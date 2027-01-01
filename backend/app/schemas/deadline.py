from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.timezones import as_utc

Kind = Literal["quiz", "assignment", "exam", "other"]


def _clean_title(v):
    if v is None:
        raise ValueError("cannot be null")
    v = v.strip()
    if not v:
        raise ValueError("cannot be empty")
    return v


def _clean_optional(v):
    if v is None:
        return None
    v = v.strip()
    return v or None


class DeadlineCreate(BaseModel):
    """due_at: an ISO date-time. Without a time zone it is read as APP_TIMEZONE
    (Pakistan time by default), e.g. "2027-01-05T09:00"."""
    title: str = Field(..., min_length=1, max_length=200)
    kind: Kind = "other"
    description: Optional[str] = Field(None, max_length=5000)
    due_at: datetime

    @field_validator("title")
    @classmethod
    def validate_title(cls, v):
        return _clean_title(v)

    @field_validator("description")
    @classmethod
    def validate_description(cls, v):
        return _clean_optional(v)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, v):
        return as_utc(v, naive_is_local=True)


class DeadlineUpdate(BaseModel):
    """Only the fields sent change. A new due_at sends the reminder again for the new date."""
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    kind: Optional[Kind] = None
    description: Optional[str] = Field(None, max_length=5000)
    due_at: Optional[datetime] = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v):
        return _clean_title(v)

    @field_validator("description")
    @classmethod
    def validate_description(cls, v):
        return _clean_optional(v)

    @field_validator("due_at")
    @classmethod
    def validate_due_at(cls, v):
        if v is None:
            raise ValueError("cannot be null")
        return as_utc(v, naive_is_local=True)


class DeadlineOut(BaseModel):
    """What the course's teacher sees, including how the reminder went."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    course_id: UUID
    title: str
    kind: str
    description: Optional[str] = None
    due_at: datetime
    announcement_id: Optional[UUID] = None        # set when the agent found it in an announcement
    reminder_sent_at: Optional[datetime] = None
    reminders_sent: int
    reminders_failed: int
    created_at: datetime
    updated_at: datetime


class StudentDeadlineOut(BaseModel):
    """What an enrolled student sees."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    kind: str
    description: Optional[str] = None
    due_at: datetime
