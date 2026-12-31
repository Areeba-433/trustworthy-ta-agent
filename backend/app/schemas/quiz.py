from typing import List, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.generation.quiz import MAX_INSTRUCTIONS, MAX_QUESTIONS


class QuizCreate(BaseModel):
    """What the teacher asks for. Empty resource_ids means every READY file of the course."""
    topic: str = Field(min_length=2, max_length=200)
    kind: Literal["mcq", "true_false", "short_answer", "fill_blank"] = "mcq"
    count: int = Field(5, ge=1, le=MAX_QUESTIONS)
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    instructions: str = Field("", max_length=MAX_INSTRUCTIONS)
    resource_ids: List[UUID] = Field(default_factory=list, max_length=20)

    @field_validator("topic", "instructions")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()
