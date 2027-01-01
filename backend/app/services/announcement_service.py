"""
AnnouncementService - a teacher posts messages to a course; students read them.

Rules:
  - only the teacher who owns an active course can post, list, edit or delete
    its announcements (another teacher's course looks "not found");
  - only students enrolled in the active course can read them;
  - students are emailed when an announcement is posted; an edit emails them
    again only if the teacher asks (notify_students) and the text changed;
  - email goes only to enrolled students whose account is active and verified.
"""

from typing import List, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.announcement import Announcement
from app.models.enrollment import Enrollment
from app.models.user import User
from app.schemas.announcement import AnnouncementCreate, AnnouncementUpdate
from app.services.course_service import CourseService
from app.services.enrollment_service import EnrollmentService


class AnnouncementNotFoundError(Exception):
    """The announcement does not exist in this course."""


class AnnouncementService:
    def __init__(self, db: Session):
        self.db = db

    # ---------- teacher ----------

    def create(self, teacher_id: UUID, course_id: UUID, data: AnnouncementCreate) -> Announcement:
        # Raises CourseNotFoundError for another teacher's or a deleted course.
        CourseService(self.db).get_course(teacher_id, course_id)
        announcement = Announcement(
            course_id=course_id,
            author_id=teacher_id,
            title=data.title,
            body=data.body,
        )
        self.db.add(announcement)
        self.db.commit()
        self.db.refresh(announcement)
        return announcement

    def list_for_teacher(self, teacher_id: UUID, course_id: UUID) -> List[Announcement]:
        CourseService(self.db).get_course(teacher_id, course_id)
        return self._list(course_id)

    def update(
        self,
        teacher_id: UUID,
        course_id: UUID,
        announcement_id: UUID,
        data: AnnouncementUpdate,
    ) -> Tuple[Announcement, bool]:
        """Apply the fields sent; return the announcement and whether its text changed."""
        announcement = self._get_for_teacher(teacher_id, course_id, announcement_id)
        changed = False
        for field, value in data.model_dump(exclude_unset=True, exclude={"notify_students"}).items():
            if getattr(announcement, field) != value:
                setattr(announcement, field, value)
                changed = True
        if changed:
            self.db.commit()
            self.db.refresh(announcement)
        return announcement, changed

    def delete(self, teacher_id: UUID, course_id: UUID, announcement_id: UUID) -> None:
        announcement = self._get_for_teacher(teacher_id, course_id, announcement_id)
        self.db.delete(announcement)
        self.db.commit()

    # ---------- student ----------

    def list_for_student(self, student_id: UUID, course_id: UUID) -> List[Announcement]:
        # Raises NotEnrolledError if not enrolled or the course is deleted.
        EnrollmentService(self.db).get_student_course(student_id, course_id)
        return self._list(course_id)

    # ---------- for the email job ----------

    def recipient_emails(self, course_id: UUID) -> List[str]:
        """Emails of enrolled students with an active, verified account."""
        rows = (
            self.db.query(User.email)
            .join(Enrollment, Enrollment.student_id == User.id)
            .filter(
                Enrollment.course_id == course_id,
                User.is_active.is_(True),
                User.is_verified.is_(True),
            )
            .order_by(User.email)
            .all()
        )
        return [email for (email,) in rows]

    # ---------- helpers ----------

    def _list(self, course_id: UUID) -> List[Announcement]:
        return (
            self.db.query(Announcement)
            .filter(Announcement.course_id == course_id)
            .order_by(Announcement.created_at.desc())
            .all()
        )

    def _get_for_teacher(
        self, teacher_id: UUID, course_id: UUID, announcement_id: UUID
    ) -> Announcement:
        CourseService(self.db).get_course(teacher_id, course_id)
        announcement = (
            self.db.query(Announcement)
            .filter(
                Announcement.id == announcement_id,
                Announcement.course_id == course_id,
            )
            .first()
        )
        if announcement is None:
            raise AnnouncementNotFoundError()
        return announcement
