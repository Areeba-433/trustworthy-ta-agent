"""The agent finds the deadline in an announcement and schedules its reminder by itself.
A fake model gives fixed replies; no Ollama is needed."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base
from app.generation.llm import LLMError
from app.models.announcement import Announcement
from app.models.course import Course
from app.models.course_deadline import CourseDeadline
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.announcement import AnnouncementCreate, AnnouncementUpdate
from app.schemas.course import CourseCreate
from app.services.announcement_service import AnnouncementService
from app.services.course_service import CourseService
from app.services.deadline_detection import detect_and_schedule, detect_deadline
from app.services.deadline_reminders import send_due_reminders

TEACHER = uuid.uuid4()
NOW = datetime(2027, 1, 1, 16, 0, tzinfo=timezone.utc)          # Fri 01 Jan 2027, 9:00 PM in Pakistan


class FakeModel:
    """Answers chat_json with the given replies in order, and records the prompts."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def chat_json(self, system, user, schema):
        self.prompts.append((system, user))
        reply = self.replies.pop(0) if self.replies else "{}"
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return SimpleNamespace(text=text, model="fake", seconds=0.1)


def found(title="Quiz 2", kind="quiz", due="2027-01-02T10:00"):
    return {"has_deadline": True, "title": title, "kind": kind, "due": due}


NONE = {"has_deadline": False, "title": "", "kind": "other", "due": ""}


@pytest.fixture(autouse=True)
def settings_for_tests(monkeypatch):
    monkeypatch.setattr(settings, "APP_TIMEZONE", "Asia/Karachi")
    monkeypatch.setattr(settings, "DEADLINE_DETECTION", True)
    monkeypatch.setattr(settings, "DEADLINE_REMINDER_HOURS", 24)


# ---------------------------------------------------------------------------
# Reading the announcement
# ---------------------------------------------------------------------------

def test_a_deadline_is_found_and_read_as_pakistan_time():
    d = detect_deadline("Quiz", "Quiz 2 tomorrow at 10 AM", NOW, FakeModel(found()))
    assert (d.title, d.kind) == ("Quiz 2", "quiz")
    assert d.due_at == datetime(2027, 1, 2, 5, 0, tzinfo=timezone.utc)       # 10 AM PKT


def test_the_model_is_told_when_the_announcement_was_posted():
    model = FakeModel(found())
    detect_deadline("Quiz", "Kal 10 baje quiz hoga", NOW, model)
    system, user = model.prompts[0]
    assert "Friday 01 January 2027 at 21:00, Pakistan time" in system
    assert "'kal' means tomorrow" in system
    assert "Kal 10 baje quiz hoga" in user


def test_no_deadline_in_the_text():
    assert detect_deadline("Welcome", "Welcome to the course!", NOW, FakeModel(NONE)) is None


@pytest.mark.parametrize("due", ["2026-12-31T10:00", "2027-09-01T10:00", "next monday", ""])
def test_a_past_far_away_or_unreadable_date_is_ignored(due):
    assert detect_deadline("Quiz", "x", NOW, FakeModel(found(due=due))) is None


def test_a_reply_that_is_not_json_is_asked_once_more():
    model = FakeModel("Sure! Here it is:", found())
    assert detect_deadline("Quiz", "x", NOW, model).title == "Quiz 2"
    assert len(model.prompts) == 2


def test_an_unknown_kind_becomes_other_and_an_empty_title_uses_the_announcement():
    d = detect_deadline("Project demo", "x", NOW, FakeModel(found(title=" ", kind="presentation")))
    assert (d.title, d.kind) == ("Project demo", "other")


# ---------------------------------------------------------------------------
# Scheduling, on sqlite
# ---------------------------------------------------------------------------

@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__, Enrollment.__table__,
        Announcement.__table__, CourseDeadline.__table__,
    ])
    return sessionmaker(bind=engine)


@pytest.fixture
def db(sessions):
    session = sessions()
    yield session
    session.close()


@pytest.fixture
def course(db):
    course = CourseService(db).create_course(TEACHER, CourseCreate(name="OOP", code="CS-201"))
    for name in ("ali", "sara"):
        user = User(username=name, email=f"{name}@example.com", password_hash="x",
                    role=UserRole.STUDENT, is_active=True, is_verified=True)
        db.add(user)
        db.flush()
        db.add(Enrollment(course_id=course.id, student_id=user.id))
    db.commit()
    return course


def post(db, course, body="Quiz 2 tomorrow at 10 AM, chapters 4 to 6"):
    return AnnouncementService(db).create(TEACHER, course.id, AnnouncementCreate(title="Quiz", body=body))


def linked(db, announcement_id):
    db.expire_all()
    return db.query(CourseDeadline).filter(CourseDeadline.announcement_id == announcement_id).all()


def test_a_deadline_is_added_by_itself_and_reminded(sessions, db, course):
    a = post(db, course)
    calls = []
    remind = lambda: send_due_reminders(sessions, lambda *x: calls.append(x) or True, now=NOW)
    deadline_id = detect_and_schedule(a.id, sessions, lambda: FakeModel(found()), now=NOW, remind=remind)
    [d] = linked(db, a.id)
    assert d.id == deadline_id
    assert (d.title, d.kind, d.course_id, d.created_by) == ("Quiz 2", "quiz", course.id, TEACHER)
    assert [c[0] for c in calls] == ["ali@example.com", "sara@example.com"]   # due within 24 h: reminded now


def test_an_announcement_without_a_deadline_adds_nothing(sessions, db, course):
    a = post(db, course, body="Welcome to the course!")
    assert detect_and_schedule(a.id, sessions, lambda: FakeModel(NONE), now=NOW, remind=lambda: 0) is None
    assert linked(db, a.id) == []


def test_editing_the_date_moves_the_same_deadline_and_reminds_again(sessions, db, course):
    a = post(db, course)
    first = detect_and_schedule(a.id, sessions, lambda: FakeModel(found()), now=NOW, remind=lambda: 0)
    db.query(CourseDeadline).filter(CourseDeadline.id == first).update(
        {CourseDeadline.reminder_sent_at: NOW, CourseDeadline.reminders_sent: 2})
    db.commit()
    again = detect_and_schedule(a.id, sessions, lambda: FakeModel(found(due="2027-01-04T10:00")),
                                now=NOW, remind=lambda: 0)
    [d] = linked(db, a.id)
    assert again == first                                        # still one deadline per announcement
    assert d.reminder_sent_at is None and d.reminders_sent == 0  # the new date gets its own reminder


def test_editing_the_date_out_of_the_text_removes_the_deadline(sessions, db, course):
    a = post(db, course)
    detect_and_schedule(a.id, sessions, lambda: FakeModel(found()), now=NOW, remind=lambda: 0)
    detect_and_schedule(a.id, sessions, lambda: FakeModel(NONE), now=NOW, remind=lambda: 0)
    assert linked(db, a.id) == []


def test_model_down_adds_nothing_and_does_not_fail(sessions, db, course):
    a = post(db, course)

    class Down:
        def chat_json(self, *args):
            raise LLMError("Ollama is not running")

    assert detect_and_schedule(a.id, sessions, lambda: Down(), now=NOW, remind=lambda: 0) is None
    assert linked(db, a.id) == []


def test_detection_can_be_turned_off(sessions, db, course, monkeypatch):
    monkeypatch.setattr(settings, "DEADLINE_DETECTION", False)
    a = post(db, course)
    model = FakeModel(found())
    assert detect_and_schedule(a.id, sessions, lambda: model, now=NOW, remind=lambda: 0) is None
    assert model.prompts == []


def test_a_deleted_announcement_is_skipped(sessions):
    assert detect_and_schedule(uuid.uuid4(), sessions, lambda: FakeModel(found()), now=NOW, remind=lambda: 0) is None
