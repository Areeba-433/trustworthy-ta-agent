from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.rbac import require_role
from app.models.user import User
from app.schemas.announcement import (
    AnnouncementCreate,
    AnnouncementOut,
    AnnouncementUpdate,
    StudentAnnouncementOut,
)
from app.schemas.auth import error_response, success_response
from app.services.announcement_emails import send_announcement_emails
from app.services.announcement_service import AnnouncementNotFoundError, AnnouncementService
from app.models.course_deadline import CourseDeadline
from app.services.course_service import CourseNotFoundError
from app.services.deadline_detection import detect_and_schedule
from app.services.enrollment_service import NotEnrolledError

router = APIRouter(prefix="/courses", tags=["Course Announcements"])


def _announcement_json(announcement) -> dict:
    return AnnouncementOut.model_validate(announcement).model_dump(mode="json")


def _detected(deadline) -> dict:
    return {
        "id": str(deadline.id),
        "title": deadline.title,
        "kind": deadline.kind,
        "due_at": deadline.due_at.isoformat(),
        "reminder_sent": deadline.reminder_sent_at is not None,
    }


def _detected_by_announcement(db: Session, announcements) -> dict:
    """The deadline the agent found in each announcement, if any."""
    ids = [a.id for a in announcements]
    if not ids:
        return {}
    rows = db.query(CourseDeadline).filter(CourseDeadline.announcement_id.in_(ids)).all()
    return {row.announcement_id: _detected(row) for row in rows}


def _student_announcement_json(announcement) -> dict:
    return StudentAnnouncementOut.model_validate(announcement).model_dump(mode="json")


def _error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=error_response(code, message))


def _course_not_found() -> HTTPException:
    # 404, not 403, so we don't leak whether the course exists.
    return _error(status.HTTP_404_NOT_FOUND, "COURSE_NOT_FOUND", "Course not found")


def _announcement_not_found() -> HTTPException:
    return _error(status.HTTP_404_NOT_FOUND, "ANNOUNCEMENT_NOT_FOUND", "Announcement not found")


# ---------------------------------------------------------------------------
# Student route
# ---------------------------------------------------------------------------

@router.get("/enrolled/{course_id}/announcements")
def list_enrolled_course_announcements(
    course_id: UUID,
    student: User = Depends(require_role("STUDENT")),
    db: Session = Depends(get_db),
):
    try:
        announcements = AnnouncementService(db).list_for_student(student.id, course_id)
    except NotEnrolledError:
        raise _error(
            status.HTTP_404_NOT_FOUND, "NOT_ENROLLED", "You are not enrolled in this course"
        )
    return success_response(
        "Announcements fetched",
        {"announcements": [_student_announcement_json(a) for a in announcements]},
    )


# ---------------------------------------------------------------------------
# Teacher routes
# ---------------------------------------------------------------------------

@router.post("/{course_id}/announcements", status_code=status.HTTP_201_CREATED)
def create_announcement(
    course_id: UUID,
    data: AnnouncementCreate,
    background: BackgroundTasks,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        announcement = AnnouncementService(db).create(teacher.id, course_id, data)
    except CourseNotFoundError:
        raise _course_not_found()
    # Emailed after this answer is sent; emails_sent / emails_failed are filled in
    # when the job is done, and show in the teacher's list.
    background.add_task(send_announcement_emails, announcement.id)
    # The agent then looks for a deadline in the text and, if it finds one, adds it with
    # its reminder; the teacher's list shows it as detected_deadline.
    if settings.DEADLINE_DETECTION:
        background.add_task(detect_and_schedule, announcement.id)
    return success_response(
        "Announcement posted. Students are being emailed.",
        {"announcement": _announcement_json(announcement),
         "deadline_detection": settings.DEADLINE_DETECTION},
    )


@router.get("/{course_id}/announcements")
def list_course_announcements(
    course_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        announcements = AnnouncementService(db).list_for_teacher(teacher.id, course_id)
    except CourseNotFoundError:
        raise _course_not_found()
    detected = _detected_by_announcement(db, announcements)
    items = []
    for a in announcements:
        item = _announcement_json(a)
        item["detected_deadline"] = detected.get(a.id)
        items.append(item)
    return success_response("Announcements fetched", {"announcements": items})


@router.patch("/{course_id}/announcements/{announcement_id}")
def update_announcement(
    course_id: UUID,
    announcement_id: UUID,
    data: AnnouncementUpdate,
    background: BackgroundTasks,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    """Edit the title or message. Quiet by default; with notify_students=true the
    students are emailed again ("Updated: ...") if the text really changed."""
    try:
        announcement, changed = AnnouncementService(db).update(
            teacher.id, course_id, announcement_id, data
        )
    except CourseNotFoundError:
        raise _course_not_found()
    except AnnouncementNotFoundError:
        raise _announcement_not_found()
    notified = data.notify_students and changed
    if notified:
        background.add_task(send_announcement_emails, announcement.id, updated=True)
    if changed and settings.DEADLINE_DETECTION:
        # New text: find the deadline again (it may have moved, or be gone).
        background.add_task(detect_and_schedule, announcement.id)
    message = "Announcement updated. Students are being emailed." if notified else "Announcement updated"
    return success_response(
        message,
        {"announcement": _announcement_json(announcement), "students_notified": notified},
    )


@router.delete("/{course_id}/announcements/{announcement_id}")
def delete_announcement(
    course_id: UUID,
    announcement_id: UUID,
    teacher: User = Depends(require_role("TEACHER")),
    db: Session = Depends(get_db),
):
    try:
        AnnouncementService(db).delete(teacher.id, course_id, announcement_id)
    except CourseNotFoundError:
        raise _course_not_found()
    except AnnouncementNotFoundError:
        raise _announcement_not_found()
    return success_response("Announcement deleted")
