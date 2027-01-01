from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rbac import require_role
from app.models.user import User
from app.schemas.auth import error_response, success_response
from app.schemas.deadline import DeadlineCreate, DeadlineOut, DeadlineUpdate, StudentDeadlineOut
from app.services.course_service import CourseNotFoundError
from app.services.deadline_reminders import send_due_reminders
from app.services.deadline_service import DeadlineInPastError, DeadlineNotFoundError, DeadlineService
from app.services.enrollment_service import NotEnrolledError

router = APIRouter(prefix="/courses", tags=["Course Deadlines"])


def _json(deadline) -> dict:
    return DeadlineOut.model_validate(deadline).model_dump(mode="json")


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=error_response(code, message))


def _course_not_found() -> HTTPException:
    return _error(status.HTTP_404_NOT_FOUND, "COURSE_NOT_FOUND", "Course not found")


def _deadline_not_found() -> HTTPException:
    return _error(status.HTTP_404_NOT_FOUND, "DEADLINE_NOT_FOUND", "Deadline not found")


def _in_past() -> HTTPException:
    return _error(status.HTTP_400_BAD_REQUEST, "DEADLINE_IN_PAST", "The due date must be in the future")


# ---------------------------------------------------------------------------
# Student route
# ---------------------------------------------------------------------------

@router.get("/enrolled/{course_id}/deadlines")
def list_upcoming_deadlines(
    course_id: UUID,
    student: User = Depends(require_role("STUDENT")),
    db: Session = Depends(get_db),
):
    """Deadlines not yet past, soonest first."""
    try:
        deadlines = DeadlineService(db).upcoming_for_student(student.id, course_id)
    except NotEnrolledError:
        raise _error(status.HTTP_404_NOT_FOUND, "NOT_ENROLLED", "You are not enrolled in this course")
    return success_response(
        "Deadlines fetched",
        {"deadlines": [StudentDeadlineOut.model_validate(d).model_dump(mode="json") for d in deadlines]},
    )


# ---------------------------------------------------------------------------
# Teacher routes
# ---------------------------------------------------------------------------

@router.post("/{course_id}/deadlines", status_code=status.HTTP_201_CREATED)
def create_deadline(
    course_id: UUID,
    data: DeadlineCreate,
    background: BackgroundTasks,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """Add a quiz, assignment or exam date. Students are emailed a reminder
    DEADLINE_REMINDER_HOURS (24) before it; at once if it is already that close."""
    try:
        deadline = DeadlineService(db).create(teacher.id, course_id, data)
    except CourseNotFoundError:
        raise _course_not_found()
    except DeadlineInPastError:
        raise _in_past()
    background.add_task(send_due_reminders)
    return success_response("Deadline added", {"deadline": _json(deadline)})


@router.get("/{course_id}/deadlines")
def list_deadlines(
    course_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """All deadlines, past ones too, soonest first, with how the reminder went."""
    try:
        deadlines = DeadlineService(db).list_for_teacher(teacher.id, course_id)
    except CourseNotFoundError:
        raise _course_not_found()
    return success_response("Deadlines fetched", {"deadlines": [_json(d) for d in deadlines]})


@router.patch("/{course_id}/deadlines/{deadline_id}")
def update_deadline(
    course_id: UUID,
    deadline_id: UUID,
    data: DeadlineUpdate,
    background: BackgroundTasks,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """Edit a deadline. A new due date gets its own reminder."""
    try:
        deadline = DeadlineService(db).update(teacher.id, course_id, deadline_id, data)
    except CourseNotFoundError:
        raise _course_not_found()
    except DeadlineNotFoundError:
        raise _deadline_not_found()
    except DeadlineInPastError:
        raise _in_past()
    background.add_task(send_due_reminders)
    return success_response("Deadline updated", {"deadline": _json(deadline)})


@router.delete("/{course_id}/deadlines/{deadline_id}")
def delete_deadline(
    course_id: UUID,
    deadline_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        DeadlineService(db).delete(teacher.id, course_id, deadline_id)
    except CourseNotFoundError:
        raise _course_not_found()
    except DeadlineNotFoundError:
        raise _deadline_not_found()
    return success_response("Deadline deleted")
