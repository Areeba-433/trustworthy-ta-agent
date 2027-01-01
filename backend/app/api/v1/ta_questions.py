from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rbac import require_role
from app.models.user import User
from app.schemas.auth import error_response, success_response
from app.schemas.ta_question import StudentQuestionOut, TeacherQuestionOut
from app.services.course_service import CourseNotFoundError
from app.services.enrollment_service import NotEnrolledError
from app.services.ta_question_service import TaQuestionService

router = APIRouter(prefix="/courses", tags=["TA Question Log"])


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=error_response(code, message))


# ---------------------------------------------------------------------------
# Student routes
# ---------------------------------------------------------------------------

@router.get("/enrolled/{course_id}/ta/history")
def my_ta_history(
    course_id: UUID,
    limit: int = Query(100, ge=1, le=500),
    student: User = Depends(require_role("STUDENT")),
    db: Session = Depends(get_db),
):
    """The student's own questions in this course, newest first."""
    try:
        rows = TaQuestionService(db).history_for_student(student.id, course_id, limit)
    except NotEnrolledError:
        raise _error(status.HTTP_404_NOT_FOUND, "NOT_ENROLLED", "You are not enrolled in this course")
    return success_response(
        "History fetched",
        {"questions": [StudentQuestionOut.model_validate(r).model_dump(mode="json") for r in rows]},
    )


@router.delete("/enrolled/{course_id}/ta/history")
def delete_my_ta_history(
    course_id: UUID,
    student: User = Depends(require_role("STUDENT")),
    db: Session = Depends(get_db),
):
    """Delete the student's own questions in this course (also after leaving it)."""
    count = TaQuestionService(db).delete_history_for_student(student.id, course_id)
    return success_response("History deleted", {"deleted": count})


# ---------------------------------------------------------------------------
# Teacher route
# ---------------------------------------------------------------------------

@router.get("/{course_id}/ta/questions")
def list_ta_questions(
    course_id: UUID,
    unanswered: bool = False,
    limit: int = Query(100, ge=1, le=500),
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """What students asked the TA and what it answered, newest first, without names.
    ?unanswered=true shows only questions the material did not cover."""
    service = TaQuestionService(db)
    try:
        rows = service.list_for_teacher(teacher.id, course_id, unanswered, limit)
        summary = service.summary(teacher.id, course_id)
    except CourseNotFoundError:
        raise _error(status.HTTP_404_NOT_FOUND, "COURSE_NOT_FOUND", "Course not found")
    return success_response(
        "Questions fetched",
        {
            "summary": summary,
            "questions": [TeacherQuestionOut.model_validate(r).model_dump(mode="json") for r in rows],
        },
    )
