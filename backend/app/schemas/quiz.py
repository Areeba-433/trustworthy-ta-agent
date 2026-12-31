from typing import List, Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.generation.quiz import MAX_INSTRUCTIONS, MAX_QUESTIONS


class QuizPart(BaseModel):
    """One question type and how many of it to generate."""
    kind: Literal["mcq", "true_false", "short_answer", "fill_blank"]
    count: int = Field(ge=1, le=MAX_QUESTIONS)


class QuizCreate(BaseModel):
    """What the teacher asks for. Empty resource_ids means every READY file of the course."""
    topic: str = Field(min_length=2, max_length=200)
    kind: Literal["mcq", "true_false", "short_answer", "fill_blank"] = "mcq"
    kinds: List[Literal["mcq", "true_false", "short_answer", "fill_blank"]] = Field(default_factory=list, max_length=4)
    plan: List[QuizPart] = Field(default_factory=list, max_length=4)   # per-type counts; wins over kind/kinds/count
    count: int = Field(5, ge=1, le=MAX_QUESTIONS)   # used when plan is empty
    difficulty: Literal["easy", "medium", "hard"] = "medium"
    instructions: str = Field("", max_length=MAX_INSTRUCTIONS)
    resource_ids: List[UUID] = Field(default_factory=list, max_length=20)

    @field_validator("topic", "instructions")
    @classmethod
    def _trimmed(cls, value: str) -> str:
        return value.strip()

    @field_validator("kinds")
    @classmethod
    def _distinct(cls, value: list) -> list:
        if len(set(value)) != len(value):
            raise ValueError("each question type can be chosen only once")
        return value

    @field_validator("plan")
    @classmethod
    def _distinct_plan(cls, value: list) -> list:
        kinds = [part.kind for part in value]
        if len(set(kinds)) != len(kinds):
            raise ValueError("each question type can be chosen only once")
        return value
