"""The quiz routes: who may use them, which files a quiz may use, and that writing it starts in the background."""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.models.course_resource import ResourceStatus
from app.services.course_service import CourseNotFoundError

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})

USER_ID = uuid.uuid4()
COURSE_ID = uuid.uuid4()
BODY = {"topic": "pointers", "kind": "mcq", "count": 5, "difficulty": "medium", "instructions": "Use C++ examples."}


def ready_file(name="notes.pdf"):
    return SimpleNamespace(id=uuid.uuid4(), original_name=name, status=ResourceStatus.READY)


def _user(role):
    user = MagicMock()
    user.id = USER_ID
    user.role.name = role
    return user


def _as(role, files=()):
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = list(files)
    app.dependency_overrides[get_current_user] = lambda: _user(role)
    app.dependency_overrides[get_db] = lambda: db


@pytest.fixture(autouse=True)
def _clean():
    yield
    app.dependency_overrides = {}


def url(*parts):
    return "/api/v1/courses/" + "/".join(str(p) for p in parts)


def test_routes_are_registered():
    assert client.get(url(COURSE_ID, "quizzes")).status_code != 404


def test_a_student_cannot_start_a_quiz():
    _as("STUDENT")
    assert client.post(url(COURSE_ID, "quizzes"), json=BODY).status_code == 403


def test_a_teacher_starts_a_quiz_from_every_ready_file():
    files = [ready_file("a.pdf"), ready_file("b.pptx")]
    _as("TEACHER", files)
    job = {"id": str(uuid.uuid4()), "status": "queued"}
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        jobs.create_job.return_value = job
        res = client.post(url(COURSE_ID, "quizzes"), json=BODY)
    assert res.status_code == 202 and res.json()["data"]["quiz"] == job
    course_id, request, used = jobs.create_job.call_args.args
    assert course_id == COURSE_ID
    assert request == {**BODY, "instructions": "Use C++ examples.", "kinds": [], "plan": []}
    assert [f["name"] for f in used] == ["a.pdf", "b.pptx"]
    jobs.run_job.assert_called_once_with(COURSE_ID, uuid.UUID(job["id"]))     # written in the background


def test_a_teacher_can_set_a_count_per_type():
    files = [ready_file("a.pdf")]
    _as("TEACHER", files)
    job = {"id": str(uuid.uuid4()), "status": "queued"}
    body = {**BODY, "plan": [{"kind": "mcq", "count": 5}, {"kind": "true_false", "count": 2}]}
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        jobs.create_job.return_value = job
        res = client.post(url(COURSE_ID, "quizzes"), json=body)
    assert res.status_code == 202
    _, request, _ = jobs.create_job.call_args.args
    assert request["plan"] == [{"kind": "mcq", "count": 5}, {"kind": "true_false", "count": 2}]


def test_a_plan_with_a_repeated_type_is_422():
    _as("TEACHER", [ready_file("a.pdf")])
    body = {**BODY, "plan": [{"kind": "mcq", "count": 3}, {"kind": "mcq", "count": 2}]}
    with patch("app.api.v1.quizzes.CourseService"):
        assert client.post(url(COURSE_ID, "quizzes"), json=body).status_code == 422


def test_a_quiz_can_use_only_the_chosen_files():
    files = [ready_file("a.pdf"), ready_file("b.pptx")]
    _as("TEACHER", files)
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        jobs.create_job.return_value = {"id": str(uuid.uuid4())}
        client.post(url(COURSE_ID, "quizzes"), json={**BODY, "resource_ids": [str(files[1].id)]})
    assert [f["name"] for f in jobs.create_job.call_args.args[2]] == ["b.pptx"]


def test_a_chosen_file_that_is_not_ready_is_refused():
    _as("TEACHER", [ready_file()])
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        res = client.post(url(COURSE_ID, "quizzes"), json={**BODY, "resource_ids": [str(uuid.uuid4())]})
    assert res.status_code == 400 and res.json()["detail"]["error"]["code"] == "RESOURCE_NOT_READY"
    assert not jobs.create_job.called


def test_no_ready_file_means_no_quiz():
    _as("TEACHER", [])
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        res = client.post(url(COURSE_ID, "quizzes"), json=BODY)
    assert res.status_code == 409 and res.json()["detail"]["error"]["code"] == "NO_READY_FILES"
    assert not jobs.run_job.called


@pytest.mark.parametrize("change", [{"count": 0}, {"count": 16}, {"kind": "essay"}, {"difficulty": "extreme"},
                                    {"topic": " "}, {"instructions": "x" * 1001}])
def test_choices_out_of_range_are_422(change):
    _as("TEACHER", [ready_file()])
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs"):
        assert client.post(url(COURSE_ID, "quizzes"), json={**BODY, **change}).status_code == 422


def test_another_teachers_course_is_404():
    _as("TEACHER", [ready_file()])
    with patch("app.api.v1.quizzes.CourseService") as courses, patch("app.api.v1.quizzes.quiz_jobs"):
        courses.return_value.get_course.side_effect = CourseNotFoundError()
        res = client.post(url(COURSE_ID, "quizzes"), json=BODY)
    assert res.status_code == 404 and res.json()["detail"]["error"]["code"] == "COURSE_NOT_FOUND"


def test_a_teacher_reads_a_quiz_and_the_list():
    _as("TEACHER")
    quiz_id = uuid.uuid4()
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        jobs.get_job.return_value = {"id": str(quiz_id), "status": "done"}
        jobs.list_jobs.return_value = [{"id": str(quiz_id)}]
        one = client.get(url(COURSE_ID, "quizzes", quiz_id))
        many = client.get(url(COURSE_ID, "quizzes"))
    assert one.status_code == 200 and one.json()["data"]["quiz"]["status"] == "done"
    assert many.json()["data"]["quizzes"] == [{"id": str(quiz_id)}]


def test_a_missing_quiz_is_404():
    _as("TEACHER")
    with patch("app.api.v1.quizzes.CourseService"), patch("app.api.v1.quizzes.quiz_jobs") as jobs:
        jobs.get_job.return_value = None
        res = client.get(url(COURSE_ID, "quizzes", uuid.uuid4()))
    assert res.status_code == 404 and res.json()["detail"]["error"]["code"] == "QUIZ_NOT_FOUND"
