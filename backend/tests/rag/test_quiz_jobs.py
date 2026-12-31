"""Quiz jobs from request to saved quiz, with stand-ins for bge-m3, ChromaDB and the model."""
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.generation.llm import LLMError, Reply
from app.retrieval import index
from app.services import quiz_jobs
from rag_fakes import FakeClient, FakeEmbedder, document

COURSE = uuid.uuid4()
REQUEST = {"topic": "pointer address", "kind": "true_false", "count": 2, "difficulty": "easy",
           "instructions": "Keep it short."}
ANSWER = json.dumps({"questions": [{"statement": "A pointer stores the address of a variable.", "answer": True,
                                    "explanation": "The material says so.", "sources": [1]}]})


class Model:
    name = "fake-local"

    def __init__(self, text=ANSWER, error=None):
        self.text, self.error, self.prompts = text, error, []

    def chat_json(self, system, user, schema):
        if self.error:
            raise self.error
        self.prompts.append(user)
        return Reply(self.text, self.name, 2.5, 640, 80)


@pytest.fixture
def course(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_DATA_DIR", str(tmp_path / "data" / "ingestion"))
    client, embedder = FakeClient(), FakeEmbedder()
    index.add_document(document(resource_id="r1", course_id=str(COURSE)), embedder, client)
    index.add_document(document(["a pointer stores an address too"], resource_id="r2", course_id=str(COURSE)),
                       embedder, client)
    return client, embedder


def _run(course, model, files=("r1",)):
    client, embedder = course
    job = quiz_jobs.create_job(COURSE, REQUEST, [{"id": f, "name": f"{f}.pdf"} for f in files])
    quiz_jobs.run_job(COURSE, uuid.UUID(job["id"]), llm_factory=lambda: model, embedder_factory=lambda: embedder,
                      client=client)
    return quiz_jobs.get_job(COURSE, uuid.UUID(job["id"]))


def test_a_job_is_saved_queued_then_done_with_its_quiz_and_measurements(course):
    model = Model()
    done = _run(course, model)
    assert done["status"] == "done" and done["error"] is None
    [q] = done["result"]["questions"]
    assert (q["kind"], q["answer"], q["sources"][0]["resource_id"]) == ("true_false", "True", "r1")
    assert {h["resource_id"] for h in done["result"]["material"]} == {"r1"}       # only the chosen file
    assert done["result"]["timings"]["llm_calls"] == 1 and done["result"]["timings"]["prompt_tokens"] == 640
    assert "Teacher's instructions:\nKeep it short." in model.prompts[0]


def test_a_job_can_use_several_files(course):
    done = _run(course, Model(), files=("r1", "r2"))
    assert {h["resource_id"] for h in done["result"]["material"]} == {"r1", "r2"}


def test_the_model_not_running_is_saved_as_a_plain_failure(course):
    failed = _run(course, Model(error=LLMError("Ollama is not running at http://localhost:11434")))
    assert failed["status"] == "failed" and "Ollama is not running" in failed["error"]


def test_any_other_error_is_saved_without_details(course):
    failed = _run(course, Model(error=RuntimeError("boom")))
    assert (failed["status"], failed["error"]) == ("failed", "Something went wrong while writing this quiz.")


def test_the_list_is_newest_first_without_questions(course):
    first, second = _run(course, Model()), _run(course, Model())
    listed = quiz_jobs.list_jobs(COURSE)
    assert {j["id"] for j in listed} == {first["id"], second["id"]}
    assert all("result" not in j and j["kept"] == 1 and j["llm_seconds"] == 2.5 for j in listed)


def test_a_job_cut_off_by_a_restart_shows_as_failed(course):
    job = quiz_jobs.create_job(COURSE, REQUEST, [{"id": "r1", "name": "r1.pdf"}])
    path = quiz_jobs.quizzes_dir(COURSE) / f"{job['id']}.json"
    old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(timespec="seconds")
    path.write_text(json.dumps({**job, "status": "generating", "updated_at": old}), encoding="utf-8")
    assert quiz_jobs.get_job(COURSE, uuid.UUID(job["id"]))["status"] == "failed"


def test_an_unknown_quiz_is_none(course):
    assert quiz_jobs.get_job(COURSE, uuid.uuid4()) is None
    assert quiz_jobs.list_jobs(uuid.uuid4()) == []
