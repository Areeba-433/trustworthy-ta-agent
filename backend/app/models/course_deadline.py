"""
CourseDeadline model - a quiz, assignment or exam date the teacher sets for a course.

Each enrolled student is emailed one reminder DEADLINE_REMINDER_HOURS (24) before
due_at. reminder_sent_at records that it went, so it is never sent twice; moving
the deadline clears it, so a reminder goes again for the new date.

A deadline is added by the teacher, or found by the agent in an announcement
(announcement_id set; at most one per announcement, deleted with it).
"""

import uuid
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from app.core.database import Base

DEADLINE_KINDS = ("quiz", "assignment", "exam", "other")


class CourseDeadline(Base):
    __tablename__ = "course_deadlines"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id = Column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    announcement_id = Column(
        UUID(as_uuid=True),
        ForeignKey("announcements.id", ondelete="CASCADE"),
        nullable=True,
        unique=True,
    )
    title = Column(String(200), nullable=False)
    kind = Column(String(20), nullable=False, default="other", server_default=text("'other'"))
    description = Column(Text, nullable=True)
    due_at = Column(DateTime(timezone=True), nullable=False, index=True)

    # Filled in by the reminder job.
    reminder_sent_at = Column(DateTime(timezone=True), nullable=True)
    reminders_sent = Column(Integer, nullable=False, default=0, server_default=text("0"))
    reminders_failed = Column(Integer, nullable=False, default=0, server_default=text("0"))

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
