"""
DeadlineService - a teacher sets quiz, assignment and exam dates; students see upcoming ones.

Rules:
  - only the teacher who owns an active course can add, list, edit or delete its
    deadlines (another teacher's course looks "not found");
  - only enrolled students see them, and only those not yet past;
  - a deadline must be in the future when it is created or moved;
  - moving due_at clears reminder_sent_at, so a reminder goes again for the new date.
"""

from datetime import datetime, timezone
from typing import List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.timezones import as_utc
from app.models.course_deadline import CourseDeadline
from app.schemas.deadline import DeadlineCreate, DeadlineUpdate
from app.services.course_service import CourseService
from app.services.enrollment_service import EnrollmentService


class DeadlineNotFoundError(Exception):
    """The deadline does not exist in this course."""


class DeadlineInPastError(Exception):
    """The due date is not in the future."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


class DeadlineService:
    def __init__(self, db: Session, now: Optional[datetime] = None):
        self.db = db
        self.now = now or _now()

    # ---------- teacher ----------

    def create(self, teacher_id: UUID, course_id: UUID, data: DeadlineCreate) -> CourseDeadline:
        CourseService(self.db).get_course(teacher_id, course_id)   # CourseNotFoundError otherwise
        if data.due_at <= self.now:
            raise DeadlineInPastError()
        deadline = CourseDeadline(
            course_id=course_id,
            created_by=teacher_id,
            title=data.title,
            kind=data.kind,
            description=data.description,
            due_at=data.due_at,
        )
        self.db.add(deadline)
        self.db.commit()
        self.db.refresh(deadline)
        return deadline

    def list_for_teacher(self, teacher_id: UUID, course_id: UUID) -> List[CourseDeadline]:
        """All deadlines, past ones too, soonest first."""
        CourseService(self.db).get_course(teacher_id, course_id)
        return (
            self.db.query(CourseDeadline)
            .filter(CourseDeadline.course_id == course_id)
            .order_by(CourseDeadline.due_at.asc())
            .all()
        )

    def update(
        self, teacher_id: UUID, course_id: UUID, deadline_id: UUID, data: DeadlineUpdate
    ) -> CourseDeadline:
        deadline = self._get_for_teacher(teacher_id, course_id, deadline_id)
        fields = data.model_dump(exclude_unset=True)
        new_due = fields.get("due_at")
        if new_due is not None and new_due != as_utc(deadline.due_at):
            if new_due <= self.now:
                raise DeadlineInPastError()
            # A new date gets its own reminder.
            deadline.reminder_sent_at = None
            deadline.reminders_sent = 0
            deadline.reminders_failed = 0
        for field, value in fields.items():
            setattr(deadline, field, value)
        self.db.commit()
        self.db.refresh(deadline)
        return deadline

    def delete(self, teacher_id: UUID, course_id: UUID, deadline_id: UUID) -> None:
        deadline = self._get_for_teacher(teacher_id, course_id, deadline_id)
        self.db.delete(deadline)
        self.db.commit()

    # ---------- student ----------

    def upcoming_for_student(self, student_id: UUID, course_id: UUID) -> List[CourseDeadline]:
        """Deadlines not yet past, soonest first. NotEnrolledError if not enrolled."""
        EnrollmentService(self.db).get_student_course(student_id, course_id)
        return (
            self.db.query(CourseDeadline)
            .filter(CourseDeadline.course_id == course_id, CourseDeadline.due_at > self.now)
            .order_by(CourseDeadline.due_at.asc())
            .all()
        )

    # ---------- helpers ----------

    def _get_for_teacher(self, teacher_id: UUID, course_id: UUID, deadline_id: UUID) -> CourseDeadline:
        CourseService(self.db).get_course(teacher_id, course_id)
        deadline = (
            self.db.query(CourseDeadline)
            .filter(CourseDeadline.id == deadline_id, CourseDeadline.course_id == course_id)
            .populate_existing()        # fresh values: the reminder job may have changed the row
            .first()
        )
        if deadline is None:
            raise DeadlineNotFoundError()
        return deadline
