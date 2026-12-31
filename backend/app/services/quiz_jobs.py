"""Quiz jobs: a teacher's request in, a checked quiz out. The local model takes minutes on a laptop, so the quiz is
written in the background and the teacher's page asks for it every few seconds.

    create_job()  saves the request as a job, status "queued"
    run_job()     search the chosen files, make_quiz(), save the quiz: "generating", then "done" or "failed"
    get_job(), list_jobs()

Each job is one JSON file, data/generation/quizzes/<course id>/<quiz id>.json (data/ is never committed). Jobs run
one at a time, like the model itself. A job left "queued" or "generating" by a server restart shows as failed.
"""
import json
import logging
import threading
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID, uuid4

from app.core.config import settings
from app.generation.llm import LLMError, get_model
from app.generation.quiz import make_mixed_quiz
from app.ingestion.storage import write_text_atomic
from app.retrieval import index
from app.retrieval.embedder import get_embedder

logger = logging.getLogger(__name__)
_ONE_AT_A_TIME = threading.Lock()
_STALE_SECONDS = 45 * 60                  # far longer than any quiz has taken; then the job was cut off
_WRITE = threading.Lock()


def chunks_given(count: int) -> int:
    """How many chunks the model reads: more questions need more material, within the model's context."""
    if count <= 6:
        return 6
    if count <= 10:
        return 8
    return 12


def quizzes_dir(course_id: UUID) -> Path:
    return Path(settings.INGESTION_DATA_DIR).parent / "generation" / "quizzes" / str(course_id)


def create_job(course_id: UUID, request: dict, files: list[dict]) -> dict:
    """request: topic, kind, count, difficulty, instructions; files: [{"id", "name"}] of READY files to use."""
    now = _now()
    job = {"id": str(uuid4()), "course_id": str(course_id), "status": "queued", "error": None,
           "request": request, "files": files, "created_at": now, "updated_at": now, "result": None}
    _save(course_id, job)
    return job


def run_job(course_id: UUID, quiz_id: UUID, llm_factory=get_model, embedder_factory=get_embedder, client=None) -> None:
    """Never raises: a failure is saved on the job, in words the teacher can act on."""
    with _ONE_AT_A_TIME:
        job = get_job(course_id, quiz_id)
        if job is None:
            return
        _update(course_id, job, status="generating")
        try:
            request = job["request"]
            if request.get("plan"):                                # per-type counts chosen by the teacher
                plan = [(part["kind"], part["count"]) for part in request["plan"]]
            else:                                                  # one count for every selected type
                kinds = request.get("kinds") or [request["kind"]]
                plan = [(kind, request["count"]) for kind in kinds]
            most = max((count for _, count in plan), default=request["count"])
            start = time.perf_counter()
            hits = index.search(str(course_id), request["topic"], embedder_factory(),
                                k=chunks_given(most), client=client,
                                resource_ids=[f["id"] for f in job["files"]])
            search_seconds = time.perf_counter() - start
            quiz = make_mixed_quiz(request["topic"], hits, llm_factory(), plan,
                                   difficulty=request["difficulty"], instructions=request["instructions"])
            result = asdict(quiz)
            result["timings"] = {"search_seconds": round(search_seconds, 3),
                                 "llm_seconds": round(sum(r.seconds for r in quiz.replies), 3),
                                 "llm_calls": len(quiz.replies),
                                 "prompt_tokens": sum(r.prompt_tokens for r in quiz.replies),
                                 "output_tokens": sum(r.output_tokens for r in quiz.replies)}
            _update(course_id, job, status="done", result=result)
        except LLMError as error:
            _update(course_id, job, status="failed", error=f"Could not ask the local model: {error}")
        except Exception:
            logger.exception("quiz job failed: course=%s quiz=%s", course_id, quiz_id)
            _update(course_id, job, status="failed", error="Something went wrong while writing this quiz.")


def get_job(course_id: UUID, quiz_id: UUID) -> dict | None:
    path = quizzes_dir(course_id) / f"{UUID(str(quiz_id))}.json"      # a UUID: never a path out of the folder
    if not path.is_file():
        return None
    return _stale_checked(json.loads(path.read_text(encoding="utf-8")))


def list_jobs(course_id: UUID) -> list[dict]:
    """Newest first, without the questions: enough for the list of earlier quizzes."""
    folder = quizzes_dir(course_id)
    jobs = [_stale_checked(json.loads(p.read_text(encoding="utf-8"))) for p in folder.glob("*.json")] \
        if folder.is_dir() else []
    jobs.sort(key=lambda j: j["created_at"], reverse=True)
    return [{**{k: v for k, v in j.items() if k != "result"},
             "kept": len(j["result"]["questions"]) if j.get("result") else None,
             "llm_seconds": j["result"]["timings"]["llm_seconds"] if j.get("result") else None} for j in jobs]


def _stale_checked(job: dict) -> dict:
    if job["status"] in ("queued", "generating"):
        age = datetime.now(timezone.utc) - datetime.fromisoformat(job["updated_at"])
        if age.total_seconds() > _STALE_SECONDS:
            return {**job, "status": "failed", "error": "This quiz was interrupted (the server stopped). Try again."}
    return job


def _update(course_id: UUID, job: dict, **changes) -> None:
    job.update(changes, updated_at=_now())
    _save(course_id, job)


def _save(course_id: UUID, job: dict) -> None:
    folder = quizzes_dir(course_id)
    with _WRITE:
        folder.mkdir(parents=True, exist_ok=True)
        write_text_atomic(folder / f"{job['id']}.json", json.dumps(job, ensure_ascii=False, indent=2))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
