"""
The agent finds a deadline in an announcement and schedules its reminder by itself.

After a teacher posts (or edits the text of) an announcement, a background job asks
the same model the TA uses: does this announcement name a deadline, and when?
Words like "tomorrow", "kal" or "Monday" are worked out from the time of posting,
in APP_TIMEZONE (Pakistan time). A deadline found is saved as a normal course
deadline linked to the announcement, so the 24-hour reminder works as for one the
teacher added; the teacher sees it, and can correct or delete it.

Safety: a date in the past or more than MAX_DAYS ahead is ignored; at most one
deadline per announcement; if the model cannot be reached, nothing is added and
the announcement is unaffected.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.timezones import as_utc, local_zone
from app.generation.llm import ChatModel, LLMError, get_model
from app.models.announcement import Announcement
from app.models.course_deadline import DEADLINE_KINDS, CourseDeadline
from app.services.deadline_reminders import send_due_reminders

logger = logging.getLogger(__name__)

MAX_DAYS = 180          # a date further ahead than this is more likely a mistake than a deadline
_TRIES = 2              # one more call when the reply is not valid JSON

SCHEMA = {
    "type": "object",
    "properties": {
        "has_deadline": {"type": "boolean"},
        "title": {"type": "string"},
        "kind": {"type": "string", "enum": list(DEADLINE_KINDS)},
        "due": {"type": "string"},
    },
    "required": ["has_deadline", "title", "kind", "due"],
}


class _Reply(BaseModel):
    has_deadline: bool
    title: str = ""
    kind: str = "other"
    due: str = ""


@dataclass
class Detected:
    title: str
    kind: str
    due_at: datetime        # aware, UTC


def _system(now: datetime) -> str:
    local = now.astimezone(local_zone())
    return (
        "You read a teacher's course announcement, written in English or Roman Urdu, and find the "
        "one deadline it names: a quiz, assignment, exam or other due date or event students must be "
        "ready for.\n"
        f"It was posted on {local:%A %d %B %Y} at {local:%H:%M}, Pakistan time.\n"
        "Work out words like 'today', 'tomorrow', 'kal', 'parson', 'Monday' or 'next week' from that "
        "moment. In an announcement about what is coming, 'kal' means tomorrow.\n"
        "If a date has no time, use 09:00.\n"
        "If the announcement names no deadline, set has_deadline to false.\n"
        "Answer only with JSON: has_deadline, title (short, e.g. 'Quiz 2'), kind (quiz, assignment, "
        "exam or other) and due as YYYY-MM-DDTHH:MM in Pakistan time (empty when there is none)."
    )


def _parse(text: str) -> Optional[_Reply]:
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1]):
        try:
            return _Reply.model_validate(json.loads(candidate))
        except (ValueError, ValidationError):
            continue
    return None


def detect_deadline(title: str, body: str, posted_at: datetime, llm: ChatModel) -> Optional[Detected]:
    """The deadline the announcement names, or None. Raises LLMError if the model is down."""
    posted_at = as_utc(posted_at)
    user = f"Title: {title}\n\n{body}"
    reply = None
    for _ in range(_TRIES):
        reply = _parse(llm.chat_json(_system(posted_at), user, SCHEMA).text)
        if reply is not None:
            break
    if reply is None or not reply.has_deadline or not reply.due.strip():
        return None
    try:
        due_at = as_utc(datetime.fromisoformat(reply.due.strip()), naive_is_local=True)
    except ValueError:
        logger.info("deadline detection: unreadable date %r", reply.due)
        return None
    if due_at <= posted_at or due_at > posted_at + timedelta(days=MAX_DAYS):
        logger.info("deadline detection: date %s out of range, ignored", due_at.isoformat())
        return None
    kind = reply.kind if reply.kind in DEADLINE_KINDS else "other"
    name = (reply.title.strip() or title.strip())[:200]
    return Detected(title=name, kind=kind, due_at=due_at)


def detect_and_schedule(
    announcement_id: UUID,
    session_factory: Callable[[], Session] = SessionLocal,
    llm_factory: Callable[[], ChatModel] = get_model,
    now: Optional[datetime] = None,
    remind: Callable[[], int] = send_due_reminders,
) -> Optional[UUID]:
    """Background job: add, update or remove the deadline linked to this announcement.
    Returns the deadline id, or None when the announcement names no deadline."""
    if not settings.DEADLINE_DETECTION:
        return None
    now = now or datetime.now(timezone.utc)
    db = session_factory()
    try:
        announcement = db.get(Announcement, announcement_id)
        if announcement is None:
            return None
        try:
            found = detect_deadline(announcement.title, announcement.body, now, llm_factory())
        except LLMError as error:
            logger.warning("deadline detection skipped for announcement %s: %s", announcement_id, error)
            return None

        linked = (
            db.query(CourseDeadline)
            .filter(CourseDeadline.announcement_id == announcement_id)
            .populate_existing()
            .first()
        )
        if found is None:
            if linked is not None:          # the edited text no longer names a deadline
                db.delete(linked)
                db.commit()
                logger.info("announcement %s: detected deadline removed", announcement_id)
            return None

        if linked is None:
            linked = CourseDeadline(
                course_id=announcement.course_id,
                created_by=announcement.author_id,
                announcement_id=announcement_id,
            )
            db.add(linked)
        elif as_utc(linked.due_at) != found.due_at:
            linked.reminder_sent_at = None       # a new date gets its own reminder
            linked.reminders_sent = linked.reminders_failed = 0
        linked.title, linked.kind, linked.due_at = found.title, found.kind, found.due_at
        linked.description = f"From the announcement \"{announcement.title}\""[:5000]
        db.commit()
        deadline_id = linked.id
        logger.info("announcement %s: deadline %r at %s scheduled", announcement_id, found.title,
                    found.due_at.isoformat())
    except Exception:
        db.rollback()
        logger.exception("deadline detection failed for announcement %s", announcement_id)
        return None
    finally:
        db.close()

    remind()            # a deadline due within a day is reminded now, not at the next check
    return deadline_id
