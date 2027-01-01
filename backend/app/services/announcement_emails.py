"""
Email a new announcement to the course's students, in the background.

The API saves the announcement and returns at once; this job then sends one
email per student (so no student sees another's address) and records how many
were sent and how many failed on the announcement, for the teacher to see.
A failed email never stops the others. After an edit the teacher chose to
notify about, the same job runs again with updated=True: the title starts
with "Updated:" and the counts show the latest sending.
"""

import logging
from typing import Callable, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.announcement import Announcement
from app.models.course import Course
from app.services.announcement_service import AnnouncementService
from app.services.email_service import send_announcement_email

logger = logging.getLogger(__name__)


def course_label(course: Course) -> str:
    """ "Object Oriented Programming (CS-201)", or just the name when there is no code."""
    return f"{course.name} ({course.code})" if course.code else course.name


def send_announcement_emails(
    announcement_id: UUID,
    session_factory: Callable[[], Session] = SessionLocal,
    send: Callable[..., bool] = send_announcement_email,
    updated: bool = False,
) -> Tuple[int, int]:
    """Send the announcement to every recipient; return (sent, failed)."""
    db = session_factory()
    try:
        announcement = db.get(Announcement, announcement_id)
        if announcement is None:            # deleted before the job ran
            logger.info("announcement %s: gone before emailing", announcement_id)
            return 0, 0

        course = db.get(Course, announcement.course_id)
        recipients = AnnouncementService(db).recipient_emails(announcement.course_id)
        course_url = f"{settings.FRONTEND_URL}/courses/{announcement.course_id}"
        title, body, label = announcement.title, announcement.body, course_label(course)
        if updated:
            title = f"Updated: {title}"

        sent = failed = 0
        for email in recipients:
            try:
                ok = send(email, label, title, body, course_url, updated)
            except Exception:
                logger.exception("announcement %s: email to a student failed", announcement_id)
                ok = False
            if ok:
                sent += 1
            else:
                failed += 1

        announcement = db.get(Announcement, announcement_id)
        if announcement is not None:        # may have been deleted while sending
            announcement.emails_sent = sent
            announcement.emails_failed = failed
            db.commit()
        logger.info("announcement %s: %d emails sent, %d failed", announcement_id, sent, failed)
        return sent, failed
    finally:
        db.close()
