"""
ResourceService - upload, list and delete the files of a course.

Rules (see the M1 plan, storage rules S1-S10 and deletion rules D1-D7):
  - only the teacher who owns an active course can upload, list or delete;
  - allowed file types are exactly the ingestion pipeline's SUPPORTED_EXTENSIONS;
  - the file is written first, then the row is committed; if anything fails,
    the stored file is deleted again, so no orphan files are left;
  - the same file (same SHA-256) cannot be added twice to one course.
"""

import logging
import shutil
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, List, Optional
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.ingestion.precheck import SUPPORTED_EXTENSIONS
from app.models.course_resource import CourseResource, ResourceFileType, ResourceStatus
from app.services.course_service import CourseService
from app.services.enrollment_service import EnrollmentService
from app.services.file_storage import FileStorage, LocalFileStorage, SizeLimitExceeded

logger = logging.getLogger(__name__)


class ResourceNotFoundError(Exception):
    """The resource does not exist in this course."""


class ResourceNotRetryableError(Exception):
    """The resource is being processed or is already ready, so it cannot be processed again."""


class UnsupportedFileTypeError(Exception):
    """The file's extension is not one the ingestion pipeline can read."""


class EmptyFileError(Exception):
    """The uploaded file has no bytes."""


class FileTooLargeError(Exception):
    """The uploaded file is bigger than the limit for its type."""

    def __init__(self, limit_mb: int):
        super().__init__(limit_mb)
        self.limit_mb = limit_mb


class DuplicateResourceError(Exception):
    """The same file is already in this course."""


class ResourceBusyError(Exception):
    """The resource is being processed and cannot be deleted yet."""


def allowed_extensions() -> List[str]:
    return sorted(SUPPORTED_EXTENSIONS)

def max_upload_mb(source_type: str) -> int:
    """The same limits the ingestion pre-check uses: audio has its own, larger one."""
    if source_type == "audio":
        return settings.AUDIO_MAX_FILE_MB
    return settings.INGESTION_MAX_FILE_MB

class ResourceService:
    def __init__(self, db: Session, storage: Optional[FileStorage] = None):
        self.db = db
        self.storage = storage or LocalFileStorage(settings.UPLOADS_DIR)

    # ---------- teacher ----------

    def upload(
        self,
        teacher_id: UUID,
        course_id: UUID,
        filename: Optional[str],
        stream: BinaryIO,
    ) -> CourseResource:
        # Raises CourseNotFoundError for another teacher's or a deleted course.
        CourseService(self.db).get_course(teacher_id, course_id)

        original_name = PureWindowsPath(filename or "").name[:255]   # drops any folder part, / or \
        extension = Path(original_name).suffix.lower()
        source_type = SUPPORTED_EXTENSIONS.get(extension)
        if source_type is None:
            raise UnsupportedFileTypeError()

        resource_id = uuid4()
        key = f"courses/{course_id}/resources/{resource_id}/original{extension}"
        limit_mb = max_upload_mb(source_type)
        max_bytes = limit_mb * 1024 * 1024

        try:
            stored = self.storage.save(key, stream, max_bytes)
        except SizeLimitExceeded:
            raise FileTooLargeError(limit_mb)

        if stored.size_bytes == 0:
            self.storage.delete(key)
            raise EmptyFileError()

        duplicate = (
            self.db.query(CourseResource)
            .filter(
                CourseResource.course_id == course_id,
                CourseResource.sha256 == stored.sha256,
            )
            .first()
        )
        if duplicate is not None:
            self.storage.delete(key)
            raise DuplicateResourceError()

        resource = CourseResource(
            id=resource_id,
            course_id=course_id,
            uploaded_by=teacher_id,
            original_name=original_name,
            file_type=ResourceFileType(source_type.upper()),
            size_bytes=stored.size_bytes,
            sha256=stored.sha256,
            storage_key=key,
            status=ResourceStatus.UPLOADED,
        )
        self.db.add(resource)
        try:
            self.db.commit()
        except IntegrityError:
            # Two uploads of the same file at the same moment: the unique constraint caught it.
            self.db.rollback()
            self.storage.delete(key)
            raise DuplicateResourceError()
        except Exception:
            self.db.rollback()
            self.storage.delete(key)
            raise
        self.db.refresh(resource)
        logger.info(
            "resource uploaded: course=%s resource=%s by=%s type=%s bytes=%s",
            course_id, resource.id, teacher_id, resource.file_type.value, resource.size_bytes,
        )
        return resource

    def list_for_teacher(self, teacher_id: UUID, course_id: UUID) -> List[CourseResource]:
        CourseService(self.db).get_course(teacher_id, course_id)
        return (
            self.db.query(CourseResource)
            .filter(CourseResource.course_id == course_id)
            .order_by(CourseResource.created_at.desc())
            .all()
        )

    def get_for_teacher(
        self, teacher_id: UUID, course_id: UUID, resource_id: UUID
    ) -> CourseResource:
        CourseService(self.db).get_course(teacher_id, course_id)
        resource = (
            self.db.query(CourseResource)
            .filter(
                CourseResource.id == resource_id,
                CourseResource.course_id == course_id,
            )
            .first()
        )
        if resource is None:
            raise ResourceNotFoundError()
        return resource

    def check_retry(self, teacher_id: UUID, course_id: UUID, resource_id: UUID) -> CourseResource:
        """The teacher's own file, if it can be processed again: FAILED, or UPLOADED and never processed."""
        resource = self.get_for_teacher(teacher_id, course_id, resource_id)
        if resource.status not in (ResourceStatus.FAILED, ResourceStatus.UPLOADED):
            raise ResourceNotRetryableError()
        return resource

    def delete(self, teacher_id: UUID, course_id: UUID, resource_id: UUID) -> None:
        resource = self.get_for_teacher(teacher_id, course_id, resource_id)
        if resource.status == ResourceStatus.PROCESSING:
            raise ResourceBusyError()

        key = resource.storage_key
        self.db.delete(resource)        # D1: the row goes first, so nobody can see the file any more
        self.db.commit()

        try:
            self.storage.delete(key)
        except OSError:
            logger.warning("could not delete stored file %s; left for the cleanup script", key)
        # The pipeline's own output for this resource (written by M2), if any.
        shutil.rmtree(Path(settings.INGESTION_DATA_DIR) / str(resource_id), ignore_errors=True)
        logger.info("resource deleted: course=%s resource=%s by=%s", course_id, resource_id, teacher_id)

    # ---------- student ----------

    def list_for_student(self, student_id: UUID, course_id: UUID) -> List[CourseResource]:
        # Raises NotEnrolledError when not enrolled or the course is deleted.
        EnrollmentService(self.db).get_student_course(student_id, course_id)
        return (
            self.db.query(CourseResource)
            .filter(
                CourseResource.course_id == course_id,
                CourseResource.status == ResourceStatus.READY,
            )
            .order_by(CourseResource.created_at.desc())
            .all()
        )