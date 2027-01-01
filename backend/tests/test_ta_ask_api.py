"""POST /courses/{id}/ta/ask: who may ask, what comes back, and that a slow answer
does not freeze the rest of the server. Search and the model are fakes."""
import inspect
import threading
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import teaching_assistants as ta_routes
from app.core.database import get_db
from app.core.middleware.auth import get_current_user
from app.generation.llm import LLMError
from app.main import app
from app.models.teaching_assistant import TAStatus
from app.services.course_service import CourseNotFoundError
from app.services.enrollment_service import NotEnrolledError

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})

USER_ID = uuid.uuid4()
COURSE_ID = uuid.uuid4()
MOD = "app.api.v1.teaching_assistants"
HIT = SimpleNamespace(chunk_id="res1:3", cite="p. 4", title="notes.pdf", heading="Inheritance", text="A class can ...")


def url():
    return f"/api/v1/courses/{COURSE_ID}/ta/ask"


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
def fakes():
    """Course and enrollment checks pass, the TA is ACTIVE, search finds one chunk."""
    with patch(f"{MOD}.CourseService") as courses, \
            patch(f"{MOD}.EnrollmentService") as enrollments, \
            patch(f"{MOD}.TeachingAssistantService") as tas, \
            patch(f"{MOD}.search_index", return_value=[HIT]) as search, \
            patch(f"{MOD}.get_embedder"), \
            patch(f"{MOD}.get_model"), \
            patch(f"{MOD}.chat.answer_question") as answer:
        tas.return_value.get_by_course.return_value = SimpleNamespace(status=TAStatus.ACTIVE)
        answer.return_value = SimpleNamespace(text="Inheritance lets a class reuse ...", answered=True, sources=[HIT])
        yield SimpleNamespace(courses=courses, enrollments=enrollments, tas=tas, search=search, answer=answer)


def test_ask_ta_runs_in_the_thread_pool():
    assert not inspect.iscoroutinefunction(ta_routes.ask_ta)


def test_a_slow_answer_does_not_block_other_requests(fakes):
    """While the model is still 'thinking', another request must be answered at once.

    One event loop for every request, as in uvicorn: a small app with the TA router,
    used inside `with TestClient(...)`, so both requests share the same loop.
    """
    from fastapi import FastAPI

    mini = FastAPI()
    mini.include_router(ta_routes.router, prefix="/api/v1")

    @mini.get("/ping")
    async def ping():
        return {"ok": True}

    mini.dependency_overrides[get_current_user] = lambda: _user("STUDENT")
    mini.dependency_overrides[get_db] = lambda: MagicMock()

    model_started, release_model = threading.Event(), threading.Event()

    def slow_answer(*args, **kwargs):
        model_started.set()
        release_model.wait(timeout=10)
        return SimpleNamespace(text="done", answered=True, sources=[])

    fakes.answer.side_effect = slow_answer
    results, other = {}, {}

    with TestClient(mini) as shared:
        def ask():
            results["ask"] = shared.post(url(), json={"question": "What is inheritance?"})

        def quick():
            other["status"] = shared.get("/ping").status_code

        asker = threading.Thread(target=ask)
        asker.start()
        try:
            assert model_started.wait(timeout=5), "the question never reached the model"
            quick_thread = threading.Thread(target=quick)
            quick_thread.start()
            quick_thread.join(timeout=3)
            frozen = quick_thread.is_alive()
        finally:
            release_model.set()
            asker.join(timeout=10)
        assert not frozen, "the server was frozen while the TA was answering"
        assert other["status"] == 200
        assert results["ask"].status_code == 200


def test_enrolled_student_gets_an_answer_with_sources(as_role, fakes):
    as_role("STUDENT")
    res = client.post(url(), json={"question": "What is inheritance?"})
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["answered"] is True
    assert data["sources"][0] == {"chunk_id": "res1:3", "cite": "p. 4", "title": "notes.pdf",
                                  "heading": "Inheritance", "text": "A class can ..."}
    assert fakes.search.call_args.args[0] == str(COURSE_ID)     # only this course's material


def test_student_not_enrolled_is_refused(as_role, fakes):
    as_role("STUDENT")
    fakes.enrollments.return_value.get_student_course.side_effect = NotEnrolledError()
    res = client.post(url(), json={"question": "x"})
    assert res.status_code == 404                                  # does not reveal the course exists
    assert res.json()["detail"]["error"]["code"] == "COURSE_NOT_FOUND"
    fakes.answer.assert_not_called()


def test_student_cannot_ask_a_ta_that_is_not_active(as_role, fakes):
    as_role("STUDENT")
    fakes.tas.return_value.get_by_course.return_value = SimpleNamespace(status=TAStatus.DRAFT)
    res = client.post(url(), json={"question": "x"})
    assert res.status_code == 403
    assert res.json()["detail"]["error"]["code"] == "TA_NOT_ACTIVE"
    fakes.answer.assert_not_called()


def test_teacher_can_preview_a_draft_ta(as_role, fakes):
    as_role("TEACHER")
    fakes.tas.return_value.get_by_course.return_value = SimpleNamespace(status=TAStatus.DRAFT)
    assert client.post(url(), json={"question": "x"}).status_code == 200


def test_another_teacher_is_refused(as_role, fakes):
    as_role("TEACHER")
    fakes.courses.return_value.get_course.side_effect = CourseNotFoundError()
    assert client.post(url(), json={"question": "x"}).status_code == 404
    fakes.answer.assert_not_called()


def test_model_down_is_503_with_a_clear_code(as_role, fakes):
    as_role("STUDENT")
    fakes.answer.side_effect = LLMError("Ollama is not running")
    res = client.post(url(), json={"question": "x"})
    assert res.status_code == 503
    assert res.json()["detail"]["error"]["code"] == "MODEL_UNAVAILABLE"


def test_empty_question_is_422(as_role, fakes):
    as_role("STUDENT")
    assert client.post(url(), json={"question": ""}).status_code == 422
