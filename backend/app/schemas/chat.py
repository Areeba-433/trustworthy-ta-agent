"""Request body for asking the course's teaching assistant a question.

The answer is built and returned inline by the route (answer text, whether the material covered it, and the cited
sources), so there is no response model here.
"""
from typing import List, Literal, Optional

from pydantic import BaseModel, Field


class ChatTurn(BaseModel):
    """One earlier message, sent back so the assistant can follow up in context."""
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class ChatAsk(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    # The recent conversation, oldest first. Optional; the route only uses the last few turns.
    history: Optional[List[ChatTurn]] = Field(default=None, max_length=20)
