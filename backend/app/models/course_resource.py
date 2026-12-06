"""
CourseResource model - represents the 'course_resources' table.

One row per file a teacher uploaded to a course. The file itself is kept by
the storage layer (app/services/file_storage.py); this row records which
course owns it, who uploaded it, where it is stored and its processing status.

The row's id is also the ingestion resource_id used by the pipeline (M2).
"""

import enum
import uuid

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.sql import func

from app.core.database import Base


class ResourceStatus(str, enum.Enum):
    UPLOADED = "UPLOADED"        # stored, not processed yet (set by M1)
    PROCESSING = "PROCESSING"    # the ingestion job is running (set by M2)
    READY = "READY"              # chunked and indexed (set by M2)
    FAILED = "FAILED"            # processing failed, reason in status_message (set by M2)


class ResourceFileType(str, enum.Enum):
    """The same file families as the ingestion pipeline's source types."""
    PDF = "PDF"
    DOCX = "DOCX"
    PPTX = "PPTX"
    CODE = "CODE"
    TEXT = "TEXT"
    AUDIO = "AUDIO"


class CourseResource(Base):
    __tablename__ = "course_resources"
    __table_args__ = (
        UniqueConstraint("course_id", "sha256", name="uq_course_resources_course_sha256"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    course_id = Column(
        UUID(as_uuid=True),
        ForeignKey("courses.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    uploaded_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)

    original_name = Column(String(255), nullable=False)
    file_type = Column(Enum(ResourceFileType, name="resource_file_type"), nullable=False)
    size_bytes = Column(BigInteger, nullable=False)
    sha256 = Column(String(64), nullable=False)
    storage_key = Column(String(500), nullable=False)    # never sent to the frontend

    status = Column(
        Enum(ResourceStatus, name="resource_status"),
        nullable=False,
        default=ResourceStatus.UPLOADED,
    )
    status_message = Column(Text, nullable=True)
    chunk_count = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )