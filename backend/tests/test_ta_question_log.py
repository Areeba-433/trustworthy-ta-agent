"""TA question log: students' questions are saved, teachers read them without names,
students see and delete only their own, and old ones are deleted."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.ta_question import TaQuestion
from app.models.teaching_assistant import TAStatus, TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.course import CourseCreate
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.enrollment_service import NotEnrolledError
from app.services.ta_question_service import NOTICE, TaQuestionService, delete_old_questions

TEACHER_A = uuid.uuid4()
TEACHER_B = uuid.uuid4()
HIT = SimpleNamespace(chunk_id="res1:3", cite="p. 4", title="notes.pdf", heading="Inheritance", text="long text")


def answer(text="Inheritance lets a class reuse ...", answered=True, sources=(HIT,)):
    return SimpleNamespace(text=text, answered=answered, sources=list(sources),
                           reply=SimpleNamespace(model="qwen3.5:4b", seconds=12.5))


# ---------------------------------------------------------------------------
# Service, on sqlite
# ---------------------------------------------------------------------------

@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__,
        Enrollment.__table__, TaQuestion.__table__,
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


def student(db, course, name):
    user = User(username=name, email=f"{name}@example.com", password_hash="x",
                role=UserRole.STUDENT, is_active=True, is_verified=True)
    db.add(user)
    db.flush()
    if course is not None:
        db.add(Enrollment(course_id=course.id, student_id=user.id))
    db.commit()
    return user


def test_a_question_is_saved_with_its_answer_and_sources(db, course):
    ali = student(db, course, "ali")
    row = TaQuestionService(db).record(course.id, ali.id, "What is inheritance?", answer())
    assert (row.question, row.answered, row.model, row.seconds) == ("What is inheritance?", True, "qwen3.5:4b", 12.5)
    assert row.sources == [{"chunk_id": "res1:3", "cite": "p. 4", "title": "notes.pdf", "heading": "Inheritance"}]


def test_teacher_sees_questions_newest_first_and_can_filter_unanswered(db, course):
    ali = student(db, course, "ali")
    service = TaQuestionService(db)
    old = service.record(course.id, ali.id, "old question", answer())
    service.record(course.id, ali.id, "not covered", answer(text="The material does not cover this.", answered=False, sources=()))
    old.created_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()
    assert [q.question for q in service.list_for_teacher(TEACHER_A, course.id)] == ["not covered", "old question"]
    assert [q.question for q in service.list_for_teacher(TEACHER_A, course.id, unanswered=True)] == ["not covered"]
    assert service.summary(TEACHER_A, course.id) == {"total": 2, "answered": 1, "unanswered": 1, "answered_percent": 50.0}


def test_summary_of_a_course_with_no_questions(db, course):
    assert TaQuestionService(db).summary(TEACHER_A, course.id)["answered_percent"] is None


def test_another_teacher_cannot_read_the_log(db, course):
    with pytest.raises(CourseNotFoundError):
        TaQuestionService(db).list_for_teacher(TEACHER_B, course.id)
    with pytest.raises(CourseNotFoundError):
        TaQuestionService(db).summary(TEACHER_B, course.id)


def test_a_student_sees_only_their_own_questions(db, course):
    ali, sara = student(db, course, "ali"), student(db, course, "sara")
    service = TaQuestionService(db)
    service.record(course.id, ali.id, "ali's question", answer())
    service.record(course.id, sara.id, "sara's question", answer())
    assert [q.question for q in service.history_for_student(ali.id, course.id)] == ["ali's question"]


def test_a_student_not_in_the_course_has_no_history(db, course):
    outsider = student(db, None, "outsider")
    with pytest.raises(NotEnrolledError):
        TaQuestionService(db).history_for_student(outsider.id, course.id)


def test_a_student_deletes_only_their_own_history(db, course):
    ali, sara = student(db, course, "ali"), student(db, course, "sara")
    service = TaQuestionService(db)
    service.record(course.id, ali.id, "a1", answer())
    service.record(course.id, ali.id, "a2", answer())
    service.record(course.id, sara.id, "s1", answer())
    assert service.delete_history_for_student(ali.id, course.id) == 2
    assert [q.question for q in service.list_for_teacher(TEACHER_A, course.id)] == ["s1"]


def test_questions_older_than_the_retention_are_deleted(sessions, db, course):
    ali = student(db, course, "ali")
    service = TaQuestionService(db)
    old = service.record(course.id, ali.id, "from last year", answer())
    service.record(course.id, ali.id, "from today", answer())
    old.created_at = datetime.now(timezone.utc) - timedelta(days=200)
    db.commit()
    assert delete_old_questions(sessions, days=180) == 1
    db.expire_all()
    assert [q.question for q in service.list_for_teacher(TEACHER_A, course.id)] == ["from today"]


def test_a_broken_database_never_stops_the_server_start():
    broken = MagicMock()
    broken.query.side_effect = RuntimeError("database down")
    assert delete_old_questions(lambda: broken, days=180) == 0


# ---------------------------------------------------------------------------
# /ta/ask saves students' questions only
# ---------------------------------------------------------------------------

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})
COURSE_ID = uuid.uuid4()
USER_ID = uuid.uuid4()
TA = "app.api.v1.teaching_assistants"
LOG = "app.api.v1.ta_questions.TaQuestionService"


def _user(role):
    user = MagicMock()
    user.id = USER_ID
    user.role.name = role
    return user


@pytest.fixture
def as_role():
    def set_role(role):
        app.dependency_overrides[get_current_user] = lambda: _user(role)
        app.dependency_overrides[get_db] = lambda: MagicMock()
    yield set_role
    app.dependency_overrides = {}


@pytest.fixture
def ask_fakes():
    with patch(f"{TA}.CourseService"), patch(f"{TA}.EnrollmentService"), \
            patch(f"{TA}.TeachingAssistantService") as tas, \
            patch(f"{TA}.search_index", return_value=[HIT]), patch(f"{TA}.get_embedder"), \
            patch(f"{TA}.get_model"), patch(f"{TA}.chat.answer_question", return_value=answer()), \
            patch(f"{TA}.TaQuestionService") as log:
        tas.return_value.get_by_course.return_value = SimpleNamespace(status=TAStatus.ACTIVE)
        yield log


def ask():
    return client.post(f"/api/v1/courses/{COURSE_ID}/ta/ask", json={"question": "What is inheritance?"})


def test_a_students_question_is_saved_and_they_are_told(as_role, ask_fakes):
    as_role("STUDENT")
    res = ask()
    assert res.status_code == 200
    assert res.json()["data"]["notice"] == NOTICE
    course_id, student_id, question, result = ask_fakes.return_value.record.call_args.args
    assert (course_id, student_id, question) == (COURSE_ID, USER_ID, "What is inheritance?")


def test_a_teachers_preview_is_not_saved(as_role, ask_fakes):
    as_role("TEACHER")
    res = ask()
    assert res.status_code == 200
    assert "notice" not in res.json()["data"]
    ask_fakes.return_value.record.assert_not_called()


def test_the_student_still_gets_the_answer_if_saving_fails(as_role, ask_fakes):
    as_role("STUDENT")
    ask_fakes.return_value.record.side_effect = RuntimeError("database down")
    res = ask()
    assert res.status_code == 200
    assert res.json()["data"]["answer"].startswith("Inheritance")


# ---------------------------------------------------------------------------
# Log routes
# ---------------------------------------------------------------------------

def logged(**overrides):
    data = dict(id=uuid.uuid4(), course_id=COURSE_ID, student_id=uuid.uuid4(), question="What is inheritance?",
                answer="Inheritance lets ...", answered=True,
                sources=[{"chunk_id": "res1:3", "cite": "p. 4", "title": "notes.pdf", "heading": "Inheritance"}],
                model="qwen3.5:4b", seconds=12.5, created_at=datetime.now(timezone.utc))
    data.update(overrides)
    return SimpleNamespace(**data)


def test_teacher_list_has_no_student_name_or_id(as_role):
    as_role("TEACHER")
    with patch(LOG) as svc:
        svc.return_value.list_for_teacher.return_value = [logged()]
        svc.return_value.summary.return_value = {"total": 1, "answered": 1, "unanswered": 0, "answered_percent": 100.0}
        res = client.get(f"/api/v1/courses/{COURSE_ID}/ta/questions", params={"unanswered": "true"})
    assert res.status_code == 200
    data = res.json()["data"]
    item = data["questions"][0]
    assert "student_id" not in item and "username" not in item and "email" not in item
    assert item["sources"][0]["cite"] == "p. 4"
    assert data["summary"]["answered_percent"] == 100.0
    assert svc.return_value.list_for_teacher.call_args.args[2] is True      # unanswered filter passed on


def test_another_teachers_log_is_404(as_role):
    as_role("TEACHER")
    with patch(LOG) as svc:
        svc.return_value.list_for_teacher.side_effect = CourseNotFoundError()
        res = client.get(f"/api/v1/courses/{COURSE_ID}/ta/questions")
    assert res.status_code == 404


def test_student_reads_own_history(as_role):
    as_role("STUDENT")
    with patch(LOG) as svc:
        svc.return_value.history_for_student.return_value = [logged()]
        res = client.get(f"/api/v1/courses/enrolled/{COURSE_ID}/ta/history")
    assert res.status_code == 200
    item = res.json()["data"]["questions"][0]
    assert item["question"] == "What is inheritance?"
    assert "model" not in item and "student_id" not in item
    assert svc.return_value.history_for_student.call_args.args[:2] == (USER_ID, COURSE_ID)


def test_student_not_enrolled_gets_404(as_role):
    as_role("STUDENT")
    with patch(LOG) as svc:
        svc.return_value.history_for_student.side_effect = NotEnrolledError()
        res = client.get(f"/api/v1/courses/enrolled/{COURSE_ID}/ta/history")
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "NOT_ENROLLED"


def test_student_deletes_own_history(as_role):
    as_role("STUDENT")
    with patch(LOG) as svc:
        svc.return_value.delete_history_for_student.return_value = 3
        res = client.delete(f"/api/v1/courses/enrolled/{COURSE_ID}/ta/history")
    assert res.status_code == 200
    assert res.json()["data"]["deleted"] == 3
    assert svc.return_value.delete_history_for_student.call_args.args == (USER_ID, COURSE_ID)


def test_roles_cannot_use_each_others_routes(as_role):
    as_role("STUDENT")
    assert client.get(f"/api/v1/courses/{COURSE_ID}/ta/questions").status_code == 403
    as_role("TEACHER")
    assert client.get(f"/api/v1/courses/enrolled/{COURSE_ID}/ta/history").status_code == 403
    assert client.delete(f"/api/v1/courses/enrolled/{COURSE_ID}/ta/history").status_code == 403
