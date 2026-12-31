"""Quiz generation for a course's teacher: start a quiz from the course's processed files, then ask for it.

    POST /courses/{course_id}/quizzes             202: the job, "queued"; written in the background
    GET  /courses/{course_id}/quizzes             earlier quizzes, newest first (no questions)
    GET  /courses/{course_id}/quizzes/{quiz_id}   one quiz: its status, and the questions once "done"
"""
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rbac import require_role
from app.models.course_resource import CourseResource, ResourceStatus
from app.models.user import User
from app.schemas.auth import error_response, success_response
from app.schemas.quiz import QuizCreate
from app.services import quiz_jobs
from app.services.course_service import CourseNotFoundError, CourseService

router = APIRouter(prefix="/courses", tags=["Quizzes"])


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=error_response(code, message))


def _owned_course(db: Session, teacher: User, course_id: UUID) -> None:
    try:
        CourseService(db).get_course(teacher.id, course_id)
    except CourseNotFoundError:
        raise _error(status.HTTP_404_NOT_FOUND, "COURSE_NOT_FOUND", "Course not found")


@router.post("/{course_id}/quizzes", status_code=status.HTTP_202_ACCEPTED)
def create_quiz(
    course_id: UUID,
    body: QuizCreate,
    background_tasks: BackgroundTasks,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    _owned_course(db, teacher, course_id)
    ready = (
        db.query(CourseResource)
        .filter(CourseResource.course_id == course_id, CourseResource.status == ResourceStatus.READY)
        .all()
    )
    if body.resource_ids:
        chosen = {str(i) for i in body.resource_ids}
        ready = [r for r in ready if str(r.id) in chosen]
        if len(ready) < len(chosen):
            raise _error(status.HTTP_400_BAD_REQUEST, "RESOURCE_NOT_READY",
                         "Some chosen files are not in this course or not processed yet.")
    if not ready:
        raise _error(status.HTTP_409_CONFLICT, "NO_READY_FILES",
                     "There is no processed file to write a quiz from. Upload a file and wait until it is ready.")
    request = body.model_dump(mode="json", exclude={"resource_ids"})
    job = quiz_jobs.create_job(course_id, request, [{"id": str(r.id), "name": r.original_name} for r in ready])
    background_tasks.add_task(quiz_jobs.run_job, course_id, UUID(job["id"]))
    return success_response("Quiz started", {"quiz": job})


@router.get("/{course_id}/quizzes")
def list_quizzes(
    course_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    _owned_course(db, teacher, course_id)
    return success_response("Quizzes fetched", {"quizzes": quiz_jobs.list_jobs(course_id)})


@router.get("/{course_id}/quizzes/{quiz_id}")
def get_quiz(
    course_id: UUID,
    quiz_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    _owned_course(db, teacher, course_id)
    job = quiz_jobs.get_job(course_id, quiz_id)
    if job is None:
        raise _error(status.HTTP_404_NOT_FOUND, "QUIZ_NOT_FOUND", "Quiz not found")
    return success_response("Quiz fetched", {"quiz": job})
