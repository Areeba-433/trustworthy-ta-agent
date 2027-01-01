from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.rbac import require_role
from app.models.user import User
from app.schemas.auth import error_response, success_response
from app.schemas.course_resource import ResourceOut, StudentResourceOut
from app.services.course_service import CourseNotFoundError
from app.services.enrollment_service import NotEnrolledError
from app.services.material_emails import send_material_emails
from app.services.resource_processing import forget_resource, process_and_index
from app.services.resource_service import (
    DuplicateResourceError,
    EmptyFileError,
    FileTooLargeError,
    ResourceBusyError,
    ResourceNotFoundError,
    ResourceNotRetryableError,
    ResourceService,
    UnsupportedFileTypeError,
    allowed_extensions,
)

router = APIRouter(prefix="/courses", tags=["Course Resources"])


def _resource_json(resource) -> dict:
    return ResourceOut.model_validate(resource).model_dump(mode="json")


def _student_resource_json(resource) -> dict:
    return StudentResourceOut.model_validate(resource).model_dump(mode="json")


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=error_response(code, message))


def _course_not_found() -> HTTPException:
    # 404, not 403, so we don't leak whether the course exists.
    return _error(status.HTTP_404_NOT_FOUND, "COURSE_NOT_FOUND", "Course not found")


def _resource_not_found() -> HTTPException:
    return _error(status.HTTP_404_NOT_FOUND, "RESOURCE_NOT_FOUND", "Resource not found")


# ---------------------------------------------------------------------------
# Student route - declared before /{course_id} routes
# ---------------------------------------------------------------------------

@router.get("/enrolled/{course_id}/resources")
async def list_enrolled_course_resources(
    course_id: UUID,
    student: User = Depends(require_role("STUDENT")),
    db: Session = Depends(get_db),
):
    try:
        resources = ResourceService(db).list_for_student(student.id, course_id)
    except NotEnrolledError:
        raise _error(
            status.HTTP_404_NOT_FOUND, "NOT_ENROLLED", "You are not enrolled in this course"
        )
    return success_response(
        "Resources fetched",
        {"resources": [_student_resource_json(r) for r in resources]},
    )


# ---------------------------------------------------------------------------
# Teacher routes
# ---------------------------------------------------------------------------

@router.post("/{course_id}/resources", status_code=status.HTTP_201_CREATED)
def upload_resource(
    course_id: UUID,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    notify_students: bool = Form(False),
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        resource = ResourceService(db).upload(teacher.id, course_id, file.filename, file.file)
    except CourseNotFoundError:
        raise _course_not_found()
    except UnsupportedFileTypeError:
        raise _error(
            status.HTTP_400_BAD_REQUEST,
            "UNSUPPORTED_FILE_TYPE",
            "This file type is not supported. Allowed: " + ", ".join(allowed_extensions()),
        )
    except EmptyFileError:
        raise _error(status.HTTP_400_BAD_REQUEST, "EMPTY_FILE", "The file is empty")
    except FileTooLargeError as error:
        raise _error(
            413,
            "FILE_TOO_LARGE",
            f"The file is larger than {error.limit_mb} MB",
        )
    except DuplicateResourceError:
        raise _error(
            status.HTTP_409_CONFLICT,
            "DUPLICATE_RESOURCE",
            "This file has already been uploaded to this course",
        )
    # M2: processed after this answer is sent (UPLOADED -> PROCESSING -> READY or FAILED);
    # the teacher's list shows the new status when it is done.
    background.add_task(process_and_index, resource.id)
    if notify_students:
        # Runs after processing (background jobs run in order); emails only if READY.
        background.add_task(send_material_emails, resource.id)
    return success_response(
        "Resource uploaded",
        {"resource": _resource_json(resource), "students_will_be_notified": notify_students},
    )


@router.get("/{course_id}/resources")
async def list_course_resources(
    course_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        resources = ResourceService(db).list_for_teacher(teacher.id, course_id)
    except CourseNotFoundError:
        raise _course_not_found()
    return success_response(
        "Resources fetched", {"resources": [_resource_json(r) for r in resources]}
    )


@router.get("/{course_id}/resources/{resource_id}")
async def get_course_resource(
    course_id: UUID,
    resource_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        resource = ResourceService(db).get_for_teacher(teacher.id, course_id, resource_id)
    except CourseNotFoundError:
        raise _course_not_found()
    except ResourceNotFoundError:
        raise _resource_not_found()
    return success_response("Resource fetched", {"resource": _resource_json(resource)})


@router.post("/{course_id}/resources/{resource_id}/process", status_code=status.HTTP_202_ACCEPTED)
def process_course_resource(
    course_id: UUID,
    resource_id: UUID,
    background: BackgroundTasks,
    notify_students: bool = False,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """Try again: process a FAILED file (or one never processed) once more, in the background.
    With ?notify_students=true the students are emailed if it becomes READY."""
    try:
        resource = ResourceService(db).check_retry(teacher.id, course_id, resource_id)
    except CourseNotFoundError:
        raise _course_not_found()
    except ResourceNotFoundError:
        raise _resource_not_found()
    except ResourceNotRetryableError:
        raise _error(
            status.HTTP_409_CONFLICT,
            "RESOURCE_NOT_RETRYABLE",
            "This file is being processed or is already ready",
        )
    background.add_task(process_and_index, resource.id)
    if notify_students:
        background.add_task(send_material_emails, resource.id)
    return success_response(
        "Processing started",
        {"resource": _resource_json(resource), "students_will_be_notified": notify_students},
    )


@router.delete("/{course_id}/resources/{resource_id}")
def delete_course_resource(
    course_id: UUID,
    resource_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        ResourceService(db).delete(teacher.id, course_id, resource_id)
    except CourseNotFoundError:
        raise _course_not_found()
    except ResourceNotFoundError:
        raise _resource_not_found()
    except ResourceBusyError:
        raise _error(
            status.HTTP_409_CONFLICT,
            "RESOURCE_BUSY",
            "This file is being processed. Try again when processing has finished.",
        )
    forget_resource(course_id, resource_id)
    return success_response("Resource deleted")