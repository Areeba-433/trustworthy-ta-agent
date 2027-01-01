"""Course deadlines and their automatic reminder: one email per student, 24 hours
before, sent once. Fake sender and fixed clocks; no real SMTP."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.middleware.auth import get_current_user
from app.core.timezones import as_utc, local_text
from app.main import app
from app.models.course import Course
from app.models.course_deadline import CourseDeadline
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.course import CourseCreate
from app.schemas.deadline import DeadlineCreate, DeadlineUpdate
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.deadline_reminders import send_due_reminders
from app.services.deadline_service import DeadlineInPastError, DeadlineNotFoundError, DeadlineService
from app.services.email_service import send_deadline_reminder_email
from app.services.enrollment_service import NotEnrolledError

TEACHER_A = uuid.uuid4()
TEACHER_B = uuid.uuid4()
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)          # 5:00 PM in Pakistan


@pytest.fixture(autouse=True)
def pakistan_time(monkeypatch):
    monkeypatch.setattr(settings, "APP_TIMEZONE", "Asia/Karachi")
    monkeypatch.setattr(settings, "DEADLINE_REMINDER_HOURS", 24)


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__,
        Enrollment.__table__, CourseDeadline.__table__,
    ])
    return sessionmaker(bind=engine)


@pytest.fixture
def db(sessions):
    session = sessions()
    yield session
    session.close()


@pytest.fixture
def course(db):
    return CourseService(db).create_course(TEACHER_A, CourseCreate(name="OOP", code="CS-201"))


def enrol(db, course, *names):
    users = []
    for name in names:
        user = User(username=name, email=f"{name}@example.com", password_hash="x",
                    role=UserRole.STUDENT, is_active=True, is_verified=True)
        db.add(user)
        db.flush()
        db.add(Enrollment(course_id=course.id, student_id=user.id))
        users.append(user)
    db.commit()
    return users


def add(db, course, hours_from_now, title="Quiz 2", now=NOW):
    data = DeadlineCreate(title=title, kind="quiz", description="Chapters 4 to 6",
                          due_at=now + timedelta(hours=hours_from_now))
    return DeadlineService(db, now=now).create(TEACHER_A, course.id, data)


def fake_sender():
    calls = []
    return calls, (lambda *args: calls.append(args) or True)


# ---------------------------------------------------------------------------
# Dates and times
# ---------------------------------------------------------------------------

def test_a_date_without_a_time_zone_is_pakistan_time():
    d = DeadlineCreate(title="Quiz", due_at=datetime(2027, 1, 5, 9, 0))
    assert d.due_at == datetime(2027, 1, 5, 4, 0, tzinfo=timezone.utc)     # 9 AM PKT = 4 AM UTC


def test_emails_show_pakistan_time():
    assert local_text(datetime(2027, 1, 5, 4, 0, tzinfo=timezone.utc)) == "Tue 05 Jan 2027, 09:00 AM (PKT)"


def test_a_naive_value_from_the_database_is_utc():
    assert as_utc(datetime(2027, 1, 5, 4, 0)) == datetime(2027, 1, 5, 4, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("fields", [
    {"title": "", "due_at": "2027-01-05T09:00"},
    {"title": "Quiz", "due_at": "2027-01-05T09:00", "kind": "homework"},
    {"title": "Quiz"},
])
def test_bad_deadlines_are_refused(fields):
    with pytest.raises(ValidationError):
        DeadlineCreate(**fields)


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------

def test_teacher_adds_and_lists_deadlines_soonest_first(db, course):
    add(db, course, 72, title="Exam")
    add(db, course, 30, title="Quiz 2")
    titles = [d.title for d in DeadlineService(db, now=NOW).list_for_teacher(TEACHER_A, course.id)]
    assert titles == ["Quiz 2", "Exam"]


def test_a_deadline_in_the_past_is_refused(db, course):
    with pytest.raises(DeadlineInPastError):
        add(db, course, -1)


def test_another_teacher_cannot_touch_the_deadlines(db, course):
    d = add(db, course, 30)
    service = DeadlineService(db, now=NOW)
    with pytest.raises(CourseNotFoundError):
        service.list_for_teacher(TEACHER_B, course.id)
    with pytest.raises(CourseNotFoundError):
        service.update(TEACHER_B, course.id, d.id, DeadlineUpdate(title="x"))
    with pytest.raises(CourseNotFoundError):
        service.delete(TEACHER_B, course.id, d.id)


def test_a_deadline_of_another_course_is_not_found(db, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA", code="CS-301"))
    d = add(db, other, 30)
    with pytest.raises(DeadlineNotFoundError):
        DeadlineService(db, now=NOW).delete(TEACHER_A, course.id, d.id)


def test_students_see_only_upcoming_deadlines(db, course):
    [ali] = enrol(db, course, "ali")
    add(db, course, 30, title="soon")
    add(db, course, 5, title="past", now=NOW - timedelta(hours=10))           # due 5 hours ago
    titles = [d.title for d in DeadlineService(db, now=NOW).upcoming_for_student(ali.id, course.id)]
    assert titles == ["soon"]


def test_a_student_not_enrolled_sees_nothing(db, course):
    outsider = User(username="x", email="x@example.com", password_hash="x", role=UserRole.STUDENT,
                    is_active=True, is_verified=True)
    db.add(outsider)
    db.commit()
    with pytest.raises(NotEnrolledError):
        DeadlineService(db, now=NOW).upcoming_for_student(outsider.id, course.id)


# ---------------------------------------------------------------------------
# Reminders
# ---------------------------------------------------------------------------

def test_a_deadline_due_tomorrow_reminds_every_student_once(sessions, db, course):
    enrol(db, course, "ali", "sara")
    d = add(db, course, 20)
    calls, send = fake_sender()
    assert send_due_reminders(sessions, send, now=NOW) == 1
    assert [c[0] for c in calls] == ["ali@example.com", "sara@example.com"]
    to, label, title, kind, due_text, description, url = calls[0]
    assert (label, title, kind, description) == ("OOP (CS-201)", "Quiz 2", "quiz", "Chapters 4 to 6")
    assert due_text == "Sat 02 Jan 2027, 01:00 PM (PKT)"                  # 12:00 UTC + 20 h, in PKT
    assert url.endswith(f"/courses/{course.id}")

    assert send_due_reminders(sessions, send, now=NOW + timedelta(minutes=10)) == 0   # never twice
    assert len(calls) == 2
    db.expire_all()
    row = db.get(CourseDeadline, d.id)
    assert (row.reminders_sent, row.reminders_failed) == (2, 0)
    assert row.reminder_sent_at is not None


def test_a_deadline_two_days_away_waits_until_it_is_close(sessions, db, course):
    enrol(db, course, "ali")
    add(db, course, 48)
    calls, send = fake_sender()
    assert send_due_reminders(sessions, send, now=NOW) == 0
    assert send_due_reminders(sessions, send, now=NOW + timedelta(hours=25)) == 1     # now 23 h before
    assert len(calls) == 1


def test_a_past_deadline_is_never_reminded(sessions, db, course):
    enrol(db, course, "ali")
    add(db, course, 2)
    calls, send = fake_sender()
    assert send_due_reminders(sessions, send, now=NOW + timedelta(hours=3)) == 0
    assert calls == []


def test_moving_the_deadline_sends_a_new_reminder_for_the_new_date(sessions, db, course):
    enrol(db, course, "ali")
    d = add(db, course, 20)
    calls, send = fake_sender()
    send_due_reminders(sessions, send, now=NOW)
    DeadlineService(db, now=NOW).update(TEACHER_A, course.id, d.id,
                                        DeadlineUpdate(due_at=NOW + timedelta(hours=40)))
    assert send_due_reminders(sessions, send, now=NOW) == 0                           # 40 h away: not yet
    assert send_due_reminders(sessions, send, now=NOW + timedelta(hours=20)) == 1     # 20 h before the new date
    assert len(calls) == 2


def test_editing_only_the_title_does_not_remind_again(sessions, db, course):
    enrol(db, course, "ali")
    d = add(db, course, 20)
    calls, send = fake_sender()
    send_due_reminders(sessions, send, now=NOW)
    DeadlineService(db, now=NOW).update(TEACHER_A, course.id, d.id, DeadlineUpdate(title="Quiz 2 (room 5)"))
    assert send_due_reminders(sessions, send, now=NOW + timedelta(minutes=10)) == 0
    assert len(calls) == 1


def test_a_deleted_course_gets_no_reminders(sessions, db, course):
    enrol(db, course, "ali")
    add(db, course, 20)
    CourseService(db).delete_course(TEACHER_A, course.id)
    calls, send = fake_sender()
    assert send_due_reminders(sessions, send, now=NOW) == 0


def test_failed_emails_are_counted_and_do_not_stop_the_others(sessions, db, course):
    enrol(db, course, "ali", "bilal", "sara")
    d = add(db, course, 20)

    def send(to, *rest):
        if to.startswith("ali"):
            return False
        if to.startswith("bilal"):
            raise ConnectionError("down")
        return True

    send_due_reminders(sessions, send, now=NOW)
    db.expire_all()
    row = db.get(CourseDeadline, d.id)
    assert (row.reminders_sent, row.reminders_failed) == (1, 2)


def test_a_broken_database_never_crashes_the_check():
    broken = MagicMock()
    broken.query.side_effect = RuntimeError("database down")
    assert send_due_reminders(lambda: broken, lambda *a: True, now=NOW) == 0


def test_the_reminder_email_escapes_and_keeps_the_subject_on_one_line():
    with patch("app.services.email_service.send_email", return_value=True) as fake:
        send_deadline_reminder_email("ali@example.com", "OOP", "Quiz\r\nBcc: x@evil.com", "quiz",
                                     "Sat 02 Jan 2027, 01:00 PM (PKT)", "<script>x</script>",
                                     "http://localhost:5173/courses/1")
    to, subject, html = fake.call_args.args
    assert "\n" not in subject and "\r" not in subject
    assert subject == "[OOP] Reminder: Quiz Bcc: x@evil.com is due Sat 02 Jan 2027, 01:00 PM (PKT)"
    assert "<script>" not in html and "&lt;script&gt;" in html


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})
COURSE_ID = uuid.uuid4()
SVC = "app.api.v1.deadlines.DeadlineService"
REMIND = "app.api.v1.deadlines.send_due_reminders"
BODY = {"title": "Quiz 2", "kind": "quiz", "due_at": "2099-01-05T09:00"}


def fake_deadline(**overrides):
    data = dict(id=uuid.uuid4(), course_id=COURSE_ID, title="Quiz 2", kind="quiz", description=None,
                due_at=NOW + timedelta(days=3), reminder_sent_at=None, reminders_sent=0,
                reminders_failed=0, created_at=NOW, updated_at=NOW)
    data.update(overrides)
    return SimpleNamespace(**data)


@pytest.fixture
def as_role():
    def set_role(role):
        user = MagicMock()
        user.id = TEACHER_A
        user.role.name = role
        app.dependency_overrides[get_current_user] = lambda: user
        app.dependency_overrides[get_db] = lambda: MagicMock()
    yield set_role
    app.dependency_overrides = {}


def test_teacher_adds_a_deadline_and_the_reminder_check_runs(as_role):
    as_role("TEACHER")
    with patch(SVC) as svc, patch(REMIND) as remind:
        svc.return_value.create.return_value = fake_deadline()
        res = client.post(f"/api/v1/courses/{COURSE_ID}/deadlines", json=BODY)
    assert res.status_code == 201
    assert res.json()["data"]["deadline"]["title"] == "Quiz 2"
    remind.assert_called_once()


def test_a_past_date_is_400(as_role):
    as_role("TEACHER")
    with patch(SVC) as svc, patch(REMIND) as remind:
        svc.return_value.create.side_effect = DeadlineInPastError()
        res = client.post(f"/api/v1/courses/{COURSE_ID}/deadlines", json=BODY)
    assert res.status_code == 400
    assert res.json()["detail"]["error"]["code"] == "DEADLINE_IN_PAST"
    remind.assert_not_called()


def test_teacher_edits_and_deletes(as_role):
    as_role("TEACHER")
    with patch(SVC) as svc, patch(REMIND):
        svc.return_value.update.return_value = fake_deadline(title="Quiz 3")
        res = client.patch(f"/api/v1/courses/{COURSE_ID}/deadlines/{uuid.uuid4()}", json={"title": "Quiz 3"})
        assert res.status_code == 200 and res.json()["data"]["deadline"]["title"] == "Quiz 3"
        assert client.delete(f"/api/v1/courses/{COURSE_ID}/deadlines/{uuid.uuid4()}").status_code == 200


def test_missing_deadline_is_404(as_role):
    as_role("TEACHER")
    with patch(SVC) as svc:
        svc.return_value.delete.side_effect = DeadlineNotFoundError()
        res = client.delete(f"/api/v1/courses/{COURSE_ID}/deadlines/{uuid.uuid4()}")
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "DEADLINE_NOT_FOUND"


def test_student_sees_upcoming_deadlines_without_reminder_details(as_role):
    as_role("STUDENT")
    with patch(SVC) as svc:
        svc.return_value.upcoming_for_student.return_value = [fake_deadline()]
        res = client.get(f"/api/v1/courses/enrolled/{COURSE_ID}/deadlines")
    assert res.status_code == 200
    item = res.json()["data"]["deadlines"][0]
    assert item["title"] == "Quiz 2" and "reminders_sent" not in item


def test_students_cannot_add_deadlines(as_role):
    as_role("STUDENT")
    assert client.post(f"/api/v1/courses/{COURSE_ID}/deadlines", json=BODY).status_code == 403
