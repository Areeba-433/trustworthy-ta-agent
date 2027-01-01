"""The background job that emails a new announcement. A fake sender stands in for SMTP."""
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.announcement import Announcement
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.announcement import AnnouncementCreate
from app.schemas.course import CourseCreate
from app.services.announcement_emails import send_announcement_emails
from app.services.announcement_service import AnnouncementService
from app.services.course_service import CourseService
from app.services.email_service import send_announcement_email

TEACHER = uuid.uuid4()


@pytest.fixture
def sessions():
    """One in-memory database that every session shares, like the real one the job opens."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__,
        Enrollment.__table__, Announcement.__table__,
    ])
    return sessionmaker(bind=engine)


def setup(sessions, students=("ali", "bilal")):
    """A course with enrolled students and one new announcement; returns its id."""
    db = sessions()
    course = CourseService(db).create_course(TEACHER, CourseCreate(name="OOP", code="CS-201"))
    for name in students:
        user = User(username=name, email=f"{name}@example.com", password_hash="x",
                    role=UserRole.STUDENT, is_active=True, is_verified=True)
        db.add(user)
        db.flush()
        db.add(Enrollment(course_id=course.id, student_id=user.id))
    db.commit()
    announcement = AnnouncementService(db).create(
        TEACHER, course.id, AnnouncementCreate(title="Quiz on Monday", body="Chapters 1 to 3."))
    ids = announcement.id, course.id
    db.close()
    return ids


def counts(sessions, announcement_id):
    db = sessions()
    a = db.get(Announcement, announcement_id)
    out = (a.emails_sent, a.emails_failed)
    db.close()
    return out


def test_every_student_gets_one_email(sessions):
    announcement_id, course_id = setup(sessions)
    calls = []
    result = send_announcement_emails(announcement_id, sessions, send=lambda *args: calls.append(args) or True)
    assert result == (2, 0)
    assert counts(sessions, announcement_id) == (2, 0)
    assert [c[0] for c in calls] == ["ali@example.com", "bilal@example.com"]
    to, course, title, body, url, updated = calls[0]
    assert (course, title, body, updated) == ("OOP (CS-201)", "Quiz on Monday", "Chapters 1 to 3.", False)
    assert url.endswith(f"/courses/{course_id}")


def test_an_update_is_sent_with_updated_in_the_title(sessions):
    announcement_id, _ = setup(sessions)
    calls = []
    send_announcement_emails(announcement_id, sessions, send=lambda *a: calls.append(a) or True, updated=True)
    assert [c[2] for c in calls] == ["Updated: Quiz on Monday"] * 2
    assert all(c[5] is True for c in calls)
    assert counts(sessions, announcement_id) == (2, 0)


def test_failed_emails_are_counted_and_do_not_stop_the_others(sessions):
    announcement_id, _ = setup(sessions, students=("ali", "bilal", "sara"))

    def send(to, *rest):
        if to.startswith("ali"):
            return False                     # SMTP refused
        if to.startswith("bilal"):
            raise ConnectionError("down")    # unexpected error
        return True

    assert send_announcement_emails(announcement_id, sessions, send=send) == (1, 2)
    assert counts(sessions, announcement_id) == (1, 2)


def test_a_course_with_no_students_sends_nothing(sessions):
    announcement_id, _ = setup(sessions, students=())
    assert send_announcement_emails(announcement_id, sessions, send=lambda *a: True) == (0, 0)


def test_an_announcement_deleted_before_the_job_is_skipped(sessions):
    assert send_announcement_emails(uuid.uuid4(), sessions, send=lambda *a: True) == (0, 0)


def test_the_email_escapes_the_teachers_words():
    with patch("app.services.email_service.send_email", return_value=True) as fake:
        ok = send_announcement_email(
            "ali@example.com", "OOP <b>", "Quiz\r\nBcc: x@evil.com",
            "<script>alert(1)</script>\nLine two", "http://localhost:5173/courses/1")
    assert ok is True
    to, subject, html = fake.call_args.args
    assert to == "ali@example.com"
    assert "\n" not in subject and "\r" not in subject          # no header injection
    assert subject == "[OOP <b>] Quiz Bcc: x@evil.com"
    assert "<script>" not in html and "&lt;script&gt;" in html    # shown as text, not run
    assert "OOP &lt;b&gt;" in html
    assert "<br>Line two" in html                                  # line breaks kept
    assert 'href="http://localhost:5173/courses/1"' in html
    assert "New announcement in" in html


def test_an_update_email_says_updated():
    with patch("app.services.email_service.send_email", return_value=True) as fake:
        send_announcement_email("ali@example.com", "OOP", "Updated: Quiz", "Quiz cancelled",
                                "http://localhost:5173/courses/1", updated=True)
    html = fake.call_args.args[2]
    assert "Updated announcement in OOP" in html
    assert "New announcement" not in html
