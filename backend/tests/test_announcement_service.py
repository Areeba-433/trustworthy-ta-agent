"""Course announcements: who may post, read, edit and delete, and who is emailed."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base
from app.models.announcement import Announcement
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.announcement import AnnouncementCreate, AnnouncementUpdate
from app.schemas.course import CourseCreate
from app.services.announcement_service import AnnouncementNotFoundError, AnnouncementService
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.enrollment_service import NotEnrolledError

TEACHER_A = uuid.uuid4()
TEACHER_B = uuid.uuid4()


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__,
        Enrollment.__table__, Announcement.__table__,
    ])
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture
def course(db):
    return CourseService(db).create_course(TEACHER_A, CourseCreate(name="OOP", code="CS-201"))


def student(db, course=None, name="ali", active=True, verified=True):
    user = User(username=name, email=f"{name}@example.com", password_hash="x",
                role=UserRole.STUDENT, is_active=active, is_verified=verified)
    db.add(user)
    db.flush()
    if course is not None:
        db.add(Enrollment(course_id=course.id, student_id=user.id))
    db.commit()
    return user


def post(db, course, title="Quiz on Monday", body="Chapters 1 to 3."):
    return AnnouncementService(db).create(TEACHER_A, course.id, AnnouncementCreate(title=title, body=body))


def test_teacher_posts_an_announcement(db, course):
    a = post(db, course, title="  Quiz on Monday  ")
    assert a.course_id == course.id
    assert a.author_id == TEACHER_A
    assert a.title == "Quiz on Monday"                      # spaces trimmed
    assert (a.emails_sent, a.emails_failed) == (0, 0)


def test_another_teacher_cannot_post_list_edit_or_delete(db, course):
    a = post(db, course)
    service = AnnouncementService(db)
    with pytest.raises(CourseNotFoundError):
        service.create(TEACHER_B, course.id, AnnouncementCreate(title="x", body="y"))
    with pytest.raises(CourseNotFoundError):
        service.list_for_teacher(TEACHER_B, course.id)
    with pytest.raises(CourseNotFoundError):
        service.update(TEACHER_B, course.id, a.id, AnnouncementUpdate(title="hacked"))
    with pytest.raises(CourseNotFoundError):
        service.delete(TEACHER_B, course.id, a.id)


def test_a_deleted_course_takes_no_announcements(db, course):
    CourseService(db).delete_course(TEACHER_A, course.id)
    with pytest.raises(CourseNotFoundError):
        post(db, course)


def test_list_is_newest_first(db, course):
    old = post(db, course, title="old")
    new = post(db, course, title="new")
    old.created_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()
    titles = [a.title for a in AnnouncementService(db).list_for_teacher(TEACHER_A, course.id)]
    assert titles == ["new", "old"]


def test_edit_changes_only_the_fields_sent(db, course):
    a = post(db, course)
    edited, changed = AnnouncementService(db).update(
        TEACHER_A, course.id, a.id, AnnouncementUpdate(title="Quiz moved to Tuesday", notify_students=True))
    assert changed is True
    assert edited.title == "Quiz moved to Tuesday"
    assert edited.body == "Chapters 1 to 3."
    assert not hasattr(edited, "notify_students")          # a request option, not saved


def test_sending_the_same_text_is_not_a_change(db, course):
    a = post(db, course)
    _, changed = AnnouncementService(db).update(
        TEACHER_A, course.id, a.id, AnnouncementUpdate(title="  Quiz on Monday ", notify_students=True))
    assert changed is False


def test_delete_removes_it(db, course):
    a = post(db, course)
    AnnouncementService(db).delete(TEACHER_A, course.id, a.id)
    assert AnnouncementService(db).list_for_teacher(TEACHER_A, course.id) == []


def test_an_announcement_of_another_course_is_not_found(db, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA", code="CS-301"))
    a = post(db, other)
    with pytest.raises(AnnouncementNotFoundError):
        AnnouncementService(db).delete(TEACHER_A, course.id, a.id)
    with pytest.raises(AnnouncementNotFoundError):
        AnnouncementService(db).update(TEACHER_A, course.id, uuid.uuid4(), AnnouncementUpdate(title="x"))


def test_enrolled_student_reads_them_and_others_cannot(db, course):
    post(db, course)
    ali = student(db, course, "ali")
    sara = student(db, None, "sara")                        # not enrolled
    assert [a.title for a in AnnouncementService(db).list_for_student(ali.id, course.id)] == ["Quiz on Monday"]
    with pytest.raises(NotEnrolledError):
        AnnouncementService(db).list_for_student(sara.id, course.id)


def test_only_enrolled_active_verified_students_are_emailed(db, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA", code="CS-301"))
    student(db, course, "ali")
    student(db, course, "bilal")
    student(db, course, "off", active=False)
    student(db, course, "new", verified=False)
    student(db, other, "sara")
    assert AnnouncementService(db).recipient_emails(course.id) == ["ali@example.com", "bilal@example.com"]


@pytest.mark.parametrize("fields", [
    {"title": "", "body": "x"},
    {"title": "   ", "body": "x"},
    {"title": "x", "body": "   "},
    {"title": "x" * 201, "body": "x"},
    {"title": "x"},
])
def test_bad_title_or_message_is_refused(fields):
    with pytest.raises(ValidationError):
        AnnouncementCreate(**fields)
