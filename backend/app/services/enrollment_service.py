from typing import List
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.course import Course
from app.models.enrollment import Enrollment
from app.models.profile import Profile
from app.models.user import User
from app.services.course_service import CourseService


class CourseNotFoundByCodeError(Exception):
    """Join code did not match any active course."""


class AlreadyEnrolledError(Exception):
    """Student has already joined this course."""


class NotEnrolledError(Exception):
    """Student is not enrolled in this course."""


class StudentNotInCourseError(Exception):
    """The teacher tried to remove someone who is not enrolled in the course."""


class EnrollmentService:
    def __init__(self, db: Session):
        self.db = db

    def join_by_code(self, student_id: UUID, code: str) -> Course:
        normalized = code.strip().upper()
        course = (
            self.db.query(Course)
            .filter(
                Course.join_code == normalized,
                Course.is_active.is_(True),
            )
            .first()
        )
        if course is None:
            raise CourseNotFoundByCodeError()

        enrollment = Enrollment(course_id=course.id, student_id=student_id)
        self.db.add(enrollment)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise AlreadyEnrolledError()
        return course

    def list_student_courses(self, student_id: UUID) -> List[Course]:
        return (
            self.db.query(Course)
            .join(Enrollment, Enrollment.course_id == Course.id)
            .filter(
                Enrollment.student_id == student_id,
                Course.is_active.is_(True),
            )
            .order_by(Enrollment.enrolled_at.desc())
            .all()
        )

    def get_student_course(self, student_id: UUID, course_id: UUID) -> Course:
        """Return a course the student is enrolled in. Raises NotEnrolledError
        if the student is not enrolled, or the course is soft-deleted."""
        course = (
            self.db.query(Course)
            .join(Enrollment, Enrollment.course_id == Course.id)
            .filter(
                Enrollment.student_id == student_id,
                Course.id == course_id,
                Course.is_active.is_(True),
            )
            .first()
        )
        if course is None:
            raise NotEnrolledError()
        return course

    def leave_course(self, student_id: UUID, course_id: UUID) -> None:
        enrollment = (
            self.db.query(Enrollment)
            .filter(
                Enrollment.student_id == student_id,
                Enrollment.course_id == course_id,
            )
            .first()
        )
        if enrollment is None:
            return
        self.db.delete(enrollment)
        self.db.commit()

    # ---------- teacher: who joined ----------

    def list_course_students(self, teacher_id: UUID, course_id: UUID) -> List:
        """The course's students, newest first. Only the course's own teacher may
        ask (CourseNotFoundError otherwise, also for a deleted course)."""
        CourseService(self.db).get_course(teacher_id, course_id)
        return (
            self.db.query(
                User.id.label("id"),
                User.username.label("username"),
                User.email.label("email"),
                Profile.first_name.label("first_name"),
                Profile.last_name.label("last_name"),
                Enrollment.enrolled_at.label("enrolled_at"),
            )
            .join(Enrollment, Enrollment.student_id == User.id)
            .outerjoin(Profile, Profile.user_id == User.id)
            .filter(Enrollment.course_id == course_id)
            .order_by(Enrollment.enrolled_at.desc(), User.username)
            .all()
        )

    def remove_student(self, teacher_id: UUID, course_id: UUID, student_id: UUID) -> None:
        """Take a student out of the course. They can join again with the current
        code, so regenerate it too if they should stay out."""
        CourseService(self.db).get_course(teacher_id, course_id)
        enrollment = (
            self.db.query(Enrollment)
            .filter(Enrollment.course_id == course_id, Enrollment.student_id == student_id)
            .first()
        )
        if enrollment is None:
            raise StudentNotInCourseError()
        self.db.delete(enrollment)
        self.db.commit()
