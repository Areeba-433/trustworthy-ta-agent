"""
TaQuestion model - one question a student asked the course's TA, with its answer.

Rules (team proposal, 1 Jan 2027):
  - only students' questions are saved, never a teacher's preview;
  - the teacher reads them WITHOUT the student's name or id;
  - a student reads, and can delete, only their own;
  - rows older than TA_LOG_RETENTION_DAYS (180) are deleted at server start;
  - deleting the course or the student deletes their rows.
"""

import uuid
from sqlalchemy import JSON, Boolean, Column, DateTime, Float, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from app.core.database import Base


class TaQuestion(Base):
    __tablename__ = "ta_questions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id = Column(
        UUID(as_uuid=True), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False, index=True
    )
    student_id = Column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False)
    answered = Column(Boolean, nullable=False)            # False: the TA said the material does not cover it
    sources = Column(JSON, nullable=False, default=list)  # [{"chunk_id", "cite", "title", "heading"}]
    model = Column(String(100), nullable=True)
    seconds = Column(Float, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
