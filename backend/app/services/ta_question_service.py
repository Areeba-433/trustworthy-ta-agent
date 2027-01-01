"""
TaQuestionService - saves students' TA questions and answers, and reads them back.

See app/models/ta_question.py for the rules: students only, no names for the
teacher, students see and delete only their own, 180 days.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.models.ta_question import TaQuestion
from app.services.course_service import CourseService
from app.services.enrollment_service import EnrollmentService

logger = logging.getLogger(__name__)

NOTICE = "Your questions are saved (without your name) so your teacher can improve the course."


def _source(hit) -> dict:
    return {
        "chunk_id": getattr(hit, "chunk_id", None),
        "cite": getattr(hit, "cite", None),
        "title": getattr(hit, "title", None),
        "heading": getattr(hit, "heading", None),
    }


class TaQuestionService:
    def __init__(self, db: Session):
        self.db = db

    # ---------- saving (called by /ta/ask for students) ----------

    def record(self, course_id: UUID, student_id: UUID, question: str, result) -> TaQuestion:
        """Save one answered (or refused) question. `result` is chat.answer_question's Answer."""
        reply = getattr(result, "reply", None)
        row = TaQuestion(
            course_id=course_id,
            student_id=student_id,
            question=question,
            answer=result.text,
            answered=bool(result.answered),
            sources=[_source(h) for h in (result.sources or [])],
            model=getattr(reply, "model", None),
            seconds=getattr(reply, "seconds", None),
        )
        self.db.add(row)
        self.db.commit()
        return row

    # ---------- teacher ----------

    def list_for_teacher(
        self, teacher_id: UUID, course_id: UUID, unanswered: bool = False, limit: int = 100
    ) -> List[TaQuestion]:
        CourseService(self.db).get_course(teacher_id, course_id)   # CourseNotFoundError otherwise
        query = self.db.query(TaQuestion).filter(TaQuestion.course_id == course_id)
        if unanswered:
            query = query.filter(TaQuestion.answered.is_(False))
        return query.order_by(TaQuestion.created_at.desc()).limit(limit).all()

    def summary(self, teacher_id: UUID, course_id: UUID) -> dict:
        CourseService(self.db).get_course(teacher_id, course_id)
        base = self.db.query(TaQuestion).filter(TaQuestion.course_id == course_id)
        total = base.count()
        answered = base.filter(TaQuestion.answered.is_(True)).count()
        return {
            "total": total,
            "answered": answered,
            "unanswered": total - answered,
            "answered_percent": round(100 * answered / total, 1) if total else None,
        }

    # ---------- student ----------

    def history_for_student(self, student_id: UUID, course_id: UUID, limit: int = 100) -> List[TaQuestion]:
        EnrollmentService(self.db).get_student_course(student_id, course_id)   # NotEnrolledError otherwise
        return (
            self.db.query(TaQuestion)
            .filter(TaQuestion.course_id == course_id, TaQuestion.student_id == student_id)
            .order_by(TaQuestion.created_at.desc())
            .limit(limit)
            .all()
        )

    def delete_history_for_student(self, student_id: UUID, course_id: UUID) -> int:
        """Delete the student's own questions in this course; return how many.
        Works even after the student left the course."""
        count = (
            self.db.query(TaQuestion)
            .filter(TaQuestion.course_id == course_id, TaQuestion.student_id == student_id)
            .delete(synchronize_session=False)
        )
        self.db.commit()
        return count


def delete_old_questions(
    session_factory: Callable[[], Session] = SessionLocal,
    days: Optional[int] = None,
    now: Optional[datetime] = None,
) -> int:
    """At server start: delete questions older than TA_LOG_RETENTION_DAYS. Never stops the start."""
    days = settings.TA_LOG_RETENTION_DAYS if days is None else days
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    db = session_factory()
    try:
        count = (
            db.query(TaQuestion)
            .filter(TaQuestion.created_at < cutoff)
            .delete(synchronize_session=False)
        )
        db.commit()
        if count:
            logger.info("deleted %d TA question(s) older than %d days", count, days)
        return count
    except Exception:
        db.rollback()
        logger.exception("could not delete old TA questions")
        return 0
    finally:
        db.close()
