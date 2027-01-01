from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TaSource(BaseModel):
    chunk_id: Optional[str] = None
    cite: Optional[str] = None
    title: Optional[str] = None
    heading: Optional[str] = None


class TeacherQuestionOut(BaseModel):
    """What the course's teacher sees: the question and answer, with NO student name or id."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    question: str
    answer: str
    answered: bool
    sources: List[TaSource] = []
    model: Optional[str] = None
    seconds: Optional[float] = None
    created_at: datetime


class StudentQuestionOut(BaseModel):
    """A student's own question and the TA's answer."""
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    question: str
    answer: str
    answered: bool
    sources: List[TaSource] = []
    created_at: datetime
