"""
Announcement model - a message a teacher posts to one course.

Rules:
  - An announcement belongs to exactly one course and is written by its teacher.
  - Deleting the course deletes its announcements.
  - Enrolled students are emailed in the background after it is posted;
    emails_sent / emails_failed record how that went, so the teacher can see
    if some emails did not go.
"""

import uuid
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from app.core.database import Base


class Announcement(Base):
    __tablename__ = "announcements"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id = Column(
        UUID(as_uuid=True),
        ForeignKey("courses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    author_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)

    # Filled in by the background email job.
    emails_sent = Column(Integer, nullable=False, default=0, server_default=text("0"))
    emails_failed = Column(Integer, nullable=False, default=0, server_default=text("0"))

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
