"""
Deadline reminders: each enrolled student gets one email DEADLINE_REMINDER_HOURS (24)
before a deadline.

send_due_reminders() finds deadlines due within that window whose reminder has not
gone yet, claims each one with a single UPDATE (so a restart or a second server
copy never sends it twice), emails the students and saves the counts. It runs:
  - every REMINDER_CHECK_MINUTES (10) in a loop started with the server, and
  - right after a deadline is added or moved, so one due tomorrow is reminded at once.
A deadline already past is never reminded (e.g. the server was off at the time).
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.timezones import local_text
from app.models.course import Course
from app.models.course_deadline import CourseDeadline
from app.services.announcement_emails import course_label
from app.services.announcement_service import AnnouncementService
from app.services.email_service import send_deadline_reminder_email

logger = logging.getLogger(__name__)


def send_due_reminders(
    session_factory: Callable[[], Session] = SessionLocal,
    send: Callable[..., bool] = send_deadline_reminder_email,
    now: Optional[datetime] = None,
    hours: Optional[int] = None,
) -> int:
    """Remind every deadline that is due within `hours` and not yet reminded.
    Returns how many deadlines were reminded."""
    now = now or datetime.now(timezone.utc)
    hours = settings.DEADLINE_REMINDER_HOURS if hours is None else hours
    db = session_factory()
    reminded = 0
    try:
        due_ids = [
            deadline_id
            for (deadline_id,) in db.query(CourseDeadline.id)
            .join(Course, Course.id == CourseDeadline.course_id)
            .filter(
                CourseDeadline.reminder_sent_at.is_(None),
                CourseDeadline.due_at > now,
                CourseDeadline.due_at <= now + timedelta(hours=hours),
                Course.is_active.is_(True),
            )
            .all()
        ]
        for deadline_id in due_ids:
            if _claim(db, deadline_id, now):
                _remind(db, deadline_id, send)
                reminded += 1
        return reminded
    except Exception:
        db.rollback()
        logger.exception("deadline reminders: check failed")
        return reminded
    finally:
        db.close()


def _claim(db: Session, deadline_id: UUID, now: datetime) -> bool:
    """Mark the reminder as sent in one UPDATE; False if someone else already did."""
    claimed = (
        db.query(CourseDeadline)
        .filter(CourseDeadline.id == deadline_id, CourseDeadline.reminder_sent_at.is_(None))
        .update({CourseDeadline.reminder_sent_at: now}, synchronize_session=False)
    )
    db.commit()
    return claimed == 1


def _remind(db: Session, deadline_id: UUID, send: Callable[..., bool]) -> None:
    deadline = db.get(CourseDeadline, deadline_id)
    course = db.get(Course, deadline.course_id)
    recipients = AnnouncementService(db).recipient_emails(deadline.course_id)
    course_url = f"{settings.FRONTEND_URL}/courses/{deadline.course_id}"
    label, due_text = course_label(course), local_text(deadline.due_at)

    sent = failed = 0
    for email in recipients:
        try:
            ok = send(email, label, deadline.title, deadline.kind, due_text, deadline.description, course_url)
        except Exception:
            logger.exception("deadline %s: reminder to a student failed", deadline_id)
            ok = False
        if ok:
            sent += 1
        else:
            failed += 1
    deadline.reminders_sent, deadline.reminders_failed = sent, failed
    db.commit()
    logger.info("deadline %s: %d reminders sent, %d failed", deadline_id, sent, failed)


async def reminder_loop(minutes: Optional[int] = None) -> None:
    """Started with the server: check for due reminders every `minutes`."""
    minutes = settings.REMINDER_CHECK_MINUTES if minutes is None else minutes
    while True:
        await asyncio.to_thread(send_due_reminders)
        await asyncio.sleep(minutes * 60)
