"""Teachers see and manage who joined their course: list, remove, new join code."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.database import Base, get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.profile import Profile
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.course import CourseCreate
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.enrollment_service import (
    CourseNotFoundByCodeError,
    EnrollmentService,
    StudentNotInCourseError,
)

TEACHER_A = uuid.uuid4()
TEACHER_B = uuid.uuid4()


# ---------------------------------------------------------------------------
# Service, on a real (sqlite) database
# ---------------------------------------------------------------------------

@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine, tables=[
        User.__table__, Profile.__table__, Course.__table__,
        TeachingAssistant.__table__, Enrollment.__table__,
    ])
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture
def course(db):
    return CourseService(db).create_course(TEACHER_A, CourseCreate(name="OOP", code="CS-201"))


def join(db, course, name, first="Ali", days_ago=0, profile=True):
    user = User(username=name, email=f"{name}@example.com", password_hash="x",
                role=UserRole.STUDENT, is_active=True, is_verified=True)
    db.add(user)
    db.flush()
    if profile:
        db.add(Profile(user_id=user.id, first_name=first, last_name="Khan"))
    db.add(Enrollment(course_id=course.id, student_id=user.id,
                      enrolled_at=datetime.now(timezone.utc) - timedelta(days=days_ago)))
    db.commit()
    return user


def test_teacher_sees_who_joined_newest_first(db, course):
    join(db, course, "ali", days_ago=2)
    join(db, course, "sara", first="Sara", days_ago=0)
    students = EnrollmentService(db).list_course_students(TEACHER_A, course.id)
    assert [s.username for s in students] == ["sara", "ali"]
    assert (students[0].email, students[0].first_name, students[0].last_name) == ("sara@example.com", "Sara", "Khan")


def test_a_student_without_a_profile_is_still_listed(db, course):
    join(db, course, "nadia", profile=False)
    [student] = EnrollmentService(db).list_course_students(TEACHER_A, course.id)
    assert student.username == "nadia" and student.first_name is None


def test_only_this_courses_students_are_listed(db, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA", code="CS-301"))
    join(db, course, "ali")
    join(db, other, "sara")
    assert [s.username for s in EnrollmentService(db).list_course_students(TEACHER_A, course.id)] == ["ali"]


def test_another_teacher_cannot_list_remove_or_change_the_code(db, course):
    ali = join(db, course, "ali")
    with pytest.raises(CourseNotFoundError):
        EnrollmentService(db).list_course_students(TEACHER_B, course.id)
    with pytest.raises(CourseNotFoundError):
        EnrollmentService(db).remove_student(TEACHER_B, course.id, ali.id)
    with pytest.raises(CourseNotFoundError):
        CourseService(db).regenerate_join_code(TEACHER_B, course.id)
    assert len(EnrollmentService(db).list_course_students(TEACHER_A, course.id)) == 1


def test_teacher_removes_a_student(db, course):
    ali = join(db, course, "ali")
    join(db, course, "sara")
    EnrollmentService(db).remove_student(TEACHER_A, course.id, ali.id)
    assert [s.username for s in EnrollmentService(db).list_course_students(TEACHER_A, course.id)] == ["sara"]


def test_removing_someone_not_in_the_course_is_an_error(db, course):
    with pytest.raises(StudentNotInCourseError):
        EnrollmentService(db).remove_student(TEACHER_A, course.id, uuid.uuid4())


def test_new_join_code_replaces_the_old_one(db, course):
    old = course.join_code
    ali = join(db, course, "ali")
    new = CourseService(db).regenerate_join_code(TEACHER_A, course.id).join_code
    assert new != old and len(new) == 6
    late = User(username="late", email="late@example.com", password_hash="x",
                role=UserRole.STUDENT, is_active=True, is_verified=True)
    db.add(late)
    db.commit()
    with pytest.raises(CourseNotFoundByCodeError):
        EnrollmentService(db).join_by_code(late.id, old)          # the old code stops working
    assert EnrollmentService(db).join_by_code(late.id, new).id == course.id
    usernames = {s.username for s in EnrollmentService(db).list_course_students(TEACHER_A, course.id)}
    assert usernames == {"ali", "late"}                               # students already in stay in


def test_a_deleted_course_has_no_student_list(db, course):
    CourseService(db).delete_course(TEACHER_A, course.id)
    with pytest.raises(CourseNotFoundError):
        EnrollmentService(db).list_course_students(TEACHER_A, course.id)


# ---------------------------------------------------------------------------
# Routes, with the services faked
# ---------------------------------------------------------------------------

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})
COURSE_ID = uuid.uuid4()
ENROLL = "app.api.v1.courses.EnrollmentService"
COURSES = "app.api.v1.courses.CourseService"


def url(*parts):
    return "/api/v1/courses/" + "/".join(str(p) for p in parts)


def _user(role):
    user = MagicMock()
    user.id = TEACHER_A
    user.role.name = role
    return user


@pytest.fixture
def as_role():
    def set_role(role):
        app.dependency_overrides[get_current_user] = lambda: _user(role)
        app.dependency_overrides[get_db] = lambda: MagicMock()
    yield set_role
    app.dependency_overrides = {}


def test_route_lists_students(as_role):
    as_role("TEACHER")
    row = SimpleNamespace(id=uuid.uuid4(), username="ali", email="ali@example.com", first_name="Ali",
                          last_name="Khan", enrolled_at=datetime.now(timezone.utc))
    with patch(ENROLL) as svc:
        svc.return_value.list_course_students.return_value = [row]
        res = client.get(url(COURSE_ID, "students"))
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["count"] == 1
    assert data["students"][0]["email"] == "ali@example.com"
    assert "password_hash" not in data["students"][0]


def test_route_remove_student(as_role):
    as_role("TEACHER")
    student_id = uuid.uuid4()
    with patch(ENROLL) as svc:
        res = client.delete(url(COURSE_ID, "students", student_id))
    assert res.status_code == 200
    assert svc.return_value.remove_student.call_args.args == (TEACHER_A, COURSE_ID, student_id)


def test_route_remove_someone_not_in_the_course_is_404(as_role):
    as_role("TEACHER")
    with patch(ENROLL) as svc:
        svc.return_value.remove_student.side_effect = StudentNotInCourseError()
        res = client.delete(url(COURSE_ID, "students", uuid.uuid4()))
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "STUDENT_NOT_IN_COURSE"


def test_route_regenerates_the_join_code(as_role):
    as_role("TEACHER")
    with patch(COURSES) as svc:
        svc.return_value.regenerate_join_code.return_value = SimpleNamespace(join_code="NEW789")
        res = client.post(url(COURSE_ID, "join-code", "regenerate"))
    assert res.status_code == 200
    assert res.json()["data"]["join_code"] == "NEW789"


@pytest.mark.parametrize("call", [
    lambda: client.get(url(COURSE_ID, "students")),
    lambda: client.delete(url(COURSE_ID, "students", uuid.uuid4())),
    lambda: client.post(url(COURSE_ID, "join-code", "regenerate")),
])
def test_another_teachers_course_is_404(as_role, call):
    as_role("TEACHER")
    with patch(ENROLL) as enroll, patch(COURSES) as courses:
        enroll.return_value.list_course_students.side_effect = CourseNotFoundError()
        enroll.return_value.remove_student.side_effect = CourseNotFoundError()
        courses.return_value.regenerate_join_code.side_effect = CourseNotFoundError()
        res = call()
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "COURSE_NOT_FOUND"


@pytest.mark.parametrize("call", [
    lambda: client.get(url(COURSE_ID, "students")),
    lambda: client.delete(url(COURSE_ID, "students", uuid.uuid4())),
    lambda: client.post(url(COURSE_ID, "join-code", "regenerate")),
])
def test_students_cannot_use_these_routes(as_role, call):
    as_role("STUDENT")
    assert call().status_code == 403


def test_not_logged_in_is_401():
    assert client.get(url(COURSE_ID, "students")).status_code == 401
