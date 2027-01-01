import logging
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.middleware.auth import get_current_user
from app.core.rbac import require_role
from app.generation import chat
from app.generation.llm import LLMError, get_model
from app.models.teaching_assistant import TAStatus
from app.models.user import User
from app.retrieval.embedder import get_embedder
from app.retrieval.index import search as search_index
from app.schemas.auth import error_response, success_response
from app.schemas.chat import ChatAsk
from app.schemas.teaching_assistant import TAOut, TAUpdate
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.enrollment_service import EnrollmentService, NotEnrolledError
from app.services.ta_question_service import NOTICE, TaQuestionService
from app.services.teaching_assistant_service import (
    TAAccessDeniedError,
    TANotFoundError,
    TeachingAssistantService,
)

logger = logging.getLogger(__name__)

# How many retrieved chunks to give the model for one answer.
_CHAT_K = 6

router = APIRouter(prefix="/courses", tags=["Teaching Assistant"])


def _ta_json(ta) -> dict:
    return TAOut.model_validate(ta).model_dump(mode="json")


def _no_access() -> HTTPException:
    # 404 so we don't leak whether the course exists.
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=error_response("COURSE_NOT_FOUND", "Course not found"),
    )


def _ta_missing() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail=error_response("TA_NOT_FOUND", "Teaching assistant not found"),
    )


@router.get("/{course_id}/ta")
async def get_ta(
    course_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        ta = TeachingAssistantService(db).get_for_course(teacher.id, course_id)
    except TAAccessDeniedError:
        raise _no_access()
    except TANotFoundError:
        raise _ta_missing()
    return success_response("Teaching assistant fetched", {"ta": _ta_json(ta)})


@router.put("/{course_id}/ta")
async def update_ta(
    course_id: UUID,
    body: TAUpdate,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        ta = TeachingAssistantService(db).update_for_course(
            teacher.id, course_id, body
        )
    except TAAccessDeniedError:
        raise _no_access()
    except TANotFoundError:
        raise _ta_missing()
    return success_response("Teaching assistant updated", {"ta": _ta_json(ta)})


def _ta_not_active() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=error_response("TA_NOT_ACTIVE", "This teaching assistant is not available yet."),
    )


@router.post("/{course_id}/ta/ask")
def ask_ta(
    course_id: UUID,
    body: ChatAsk,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Answer a question from the course's material, with citations.

    Access: the course's teacher can always ask (preview, any TA status); an enrolled student can ask only
    when the TA is ACTIVE. The answer is written by the shared model layer (local Ollama by default) from the
    retrieved chunks alone, so nothing leaves the course's own material.

    A plain `def`, not `async def`: the search and the model call block for seconds to
    minutes, so FastAPI must run this in its thread pool. Inside `async def` they would
    block the event loop, and every other request (logins, uploads, other students)
    would wait until this answer was written.
    """
    svc = TeachingAssistantService(db)
    role = getattr(user.role, "name", None)

    if role == "TEACHER":
        try:
            CourseService(db).get_course(user.id, course_id)
        except CourseNotFoundError:
            raise _no_access()
        ta = svc.get_by_course(course_id)
    elif role == "STUDENT":
        try:
            EnrollmentService(db).get_student_course(user.id, course_id)
        except NotEnrolledError:
            raise _no_access()
        ta = svc.get_by_course(course_id)
        if ta is None or ta.status != TAStatus.ACTIVE:
            raise _ta_not_active()
    else:
        raise _no_access()

    if ta is None:
        raise _ta_missing()

    history = [(turn.role, turn.content) for turn in (body.history or [])]
    hits = search_index(str(course_id), body.question, get_embedder(), k=_CHAT_K)
    try:
        result = chat.answer_question(body.question, hits, get_model(), history)
    except LLMError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=error_response("MODEL_UNAVAILABLE", str(error)),
        )

    sources = [
        {"chunk_id": h.chunk_id, "cite": h.cite, "title": h.title, "heading": h.heading, "text": h.text}
        for h in result.sources
    ]
    data = {"answer": result.text, "answered": result.answered, "sources": sources}

    # TA question log: students' questions only (never a teacher's preview). Saving must
    # never cost the student the answer, so a failure is logged and the answer still goes out.
    if role == "STUDENT":
        try:
            TaQuestionService(db).record(course_id, user.id, body.question, result)
        except Exception:
            db.rollback()
            logger.exception("could not save a TA question for course %s", course_id)
        data["notice"] = NOTICE

    return success_response("Answer ready", data)