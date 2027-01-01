"""
Email the course's students that a new file is ready, in the background.

Queued by the upload (or retry) route only when the teacher ticks notify_students,
right after the processing job. FastAPI runs a request's background jobs one after
another, so this runs once processing has finished: it emails only if the file
became READY (a FAILED file is of no use to students). One email per student, the
same recipients as announcements; a failed email never stops the others.
"""

import logging
from typing import Callable, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.course import Course
from app.models.course_resource import CourseResource, ResourceStatus
from app.services.announcement_emails import course_label
from app.services.announcement_service import AnnouncementService
from app.services.email_service import send_material_email

logger = logging.getLogger(__name__)


def send_material_emails(
    resource_id: UUID,
    session_factory: Callable[[], Session] = SessionLocal,
    send: Callable[..., bool] = send_material_email,
) -> Tuple[int, int]:
    """Email every recipient about a READY file; return (sent, failed)."""
    db = session_factory()
    try:
        resource = db.get(CourseResource, resource_id)
        if resource is None:
            logger.info("resource %s: gone before emailing students", resource_id)
            return 0, 0
        if resource.status != ResourceStatus.READY:
            logger.info("resource %s: %s, students not emailed", resource_id, resource.status.value)
            return 0, 0

        course = db.get(Course, resource.course_id)
        recipients = AnnouncementService(db).recipient_emails(resource.course_id)
        course_url = f"{settings.FRONTEND_URL}/courses/{resource.course_id}"
        label, file_name = course_label(course), resource.original_name

        sent = failed = 0
        for email in recipients:
            try:
                ok = send(email, label, file_name, course_url)
            except Exception:
                logger.exception("resource %s: email to a student failed", resource_id)
                ok = False
            if ok:
                sent += 1
            else:
                failed += 1
        logger.info("resource %s: %d students emailed, %d failed", resource_id, sent, failed)
        return sent, failed
    finally:
        db.close()
