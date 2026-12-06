"""make_quiz(): multiple-choice questions on a topic, written by the local model from retrieved chunks only, then
checked by code before anyone sees them.

The model gets the chunks as numbered sources and must name the ones each question comes from. Code keeps a
question only if it has four different options, one answer A-D, and sources among those it was given. Every
dropped question is reported with its reason, so the teacher sees what was thrown away and why. The options are
then shuffled (the same way every run), because small models tend to put the right answer first.
"""
import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.generation.llm import ChatModel, Reply
from app.retrieval.index import Hit

LETTERS = ("A", "B", "C", "D")
MAX_QUESTIONS = 10
_TRIES = 2                                        # one more call when the reply is not JSON at all
_LABEL = re.compile(r"^\s*\(?[A-Da-d][.):]\s+")   # "B) ", "(c) ", "D. " written in front of an option
_ANSWER = re.compile(r"^\s*\(?([A-Da-d])\b")

SYSTEM = """You are a teaching assistant who writes multiple-choice quiz questions for university students.

Rules:
- Use ONLY the numbered course material the user gives you. Do not add facts from outside it.
- Every question must be answerable from that material. In "sources", list the numbers of the material it comes from.
- Each question has exactly 4 options. Exactly one is correct; the other three must be plausible but wrong according \
to the material.
- "answer" is the letter of the correct option: A, B, C or D.
- "explanation" says in one or two sentences why the answer is right, using the material. Do not refer to options \
by their letter.
- Do not ask about page numbers, slide numbers, headings, or the document itself.
- If the material is not enough for the number of questions asked, write fewer.

Reply with JSON only, in this shape:
{"questions": [{"question": "...", "options": ["...", "...", "...", "..."], "answer": "A", \
"explanation": "...", "sources": [1]}]}"""


class _Question(BaseModel):
    model_config = ConfigDict(extra="ignore")
    question: str = Field(min_length=5)
    options: list[str] = Field(min_length=4, max_length=4)
    answer: Literal["A", "B", "C", "D"]
    explanation: str = Field(min_length=1)
    sources: list[int] = Field(min_length=1)

    @field_validator("options")
    @classmethod
    def _four_different(cls, options: list[str]) -> list[str]:
        cleaned = [_LABEL.sub("", option).strip() for option in options]
        if not all(cleaned):
            raise ValueError("an option is empty")
        if len({option.casefold() for option in cleaned}) < len(cleaned):
            raise ValueError("two options are the same")
        return cleaned

    @field_validator("answer", mode="before")
    @classmethod
    def _letter(cls, answer: object) -> object:
        found = _ANSWER.match(answer) if isinstance(answer, str) else None
        return found.group(1).upper() if found else answer


class _Draft(BaseModel):
    """The shape the model is held to (its JSON schema goes to Ollama)."""
    questions: list[_Question]


_SCHEMA = _Draft.model_json_schema()


@dataclass(frozen=True)
class QuizQuestion:
    question: str
    options: tuple[str, ...]
    answer: str                     # "A" to "D"
    explanation: str
    sources: tuple[Hit, ...]        # the chunks it comes from: what the student can check it against


@dataclass
class Quiz:
    topic: str
    model: str
    questions: list[QuizQuestion]
    dropped: list[str] = field(default_factory=list)     # "question 3: two options are the same"
    replies: list[Reply] = field(default_factory=list)   # every call to the model, with its seconds and tokens
    material: list[Hit] = field(default_factory=list)    # the chunks the model was given, in order


def make_quiz(topic: str, hits: list[Hit], llm: ChatModel, n: int = 5) -> Quiz:
    if not 1 <= n <= MAX_QUESTIONS:
        raise ValueError(f"ask for 1 to {MAX_QUESTIONS} questions, not {n}")
    quiz = Quiz(topic, llm.name, [], material=list(hits))
    if not hits:
        quiz.dropped.append("no course material matched the topic, so no questions were written")
        return quiz
    prompt = _prompt(topic, hits, n)
    for _ in range(_TRIES):
        reply = llm.chat_json(SYSTEM, prompt, _SCHEMA)
        quiz.replies.append(reply)
        items = _items(reply.text)
        if items is not None:
            break
    else:
        quiz.dropped.append(f"the model's reply was not JSON with a list of questions ({_TRIES} tries)")
        return quiz
    quiz.questions, quiz.dropped = _check(items, hits, n)
    return quiz


def _prompt(topic: str, hits: list[Hit], n: int) -> str:
    parts = [f"Topic: {topic}", f"Write {n} question{'' if n == 1 else 's'}.", "", "Course material:", ""]
    for number, hit in enumerate(hits, 1):
        where = " > ".join(part for part in (hit.title, hit.heading) if part)
        parts.append(f"[{number}] ({where}, {hit.cite})\n{hit.text}\n")
    return "\n".join(parts)


def _items(text: str) -> list | None:
    """The list of questions in the reply, or None. A reply wrapped in prose or ``` fences is still read."""
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1]):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict) and isinstance(data.get("questions"), list):
            return data["questions"]
    return None


def _check(items: list, hits: list[Hit], n: int) -> tuple[list[QuizQuestion], list[str]]:
    kept: list[QuizQuestion] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for number, item in enumerate(items, 1):
        try:
            q = _Question.model_validate(item)
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(part) for part in first["loc"]) or "question"
            dropped.append(f"question {number}: {where}: {first['msg']}")
            continue
        outside = [s for s in q.sources if not 1 <= s <= len(hits)]
        key = " ".join(q.question.casefold().split())
        if outside:
            dropped.append(f"question {number}: cites source {outside[0]}, but only 1 to {len(hits)} were given")
        elif key in seen:
            dropped.append(f"question {number}: the same question again")
        elif len(kept) == n:
            dropped.append(f"question {number}: more than the {n} asked for")
        else:
            seen.add(key)
            kept.append(_shuffled(q, tuple(hits[s - 1] for s in dict.fromkeys(q.sources))))
    return kept, dropped


def _shuffled(q: _Question, sources: tuple[Hit, ...]) -> QuizQuestion:
    """The options in an order fixed by the question's text: the same quiz every run, the answer anywhere."""
    right = q.options[LETTERS.index(q.answer)]
    options = list(q.options)
    random.Random(hashlib.sha256(q.question.encode("utf-8")).digest()).shuffle(options)
    return QuizQuestion(q.question.strip(), tuple(options), LETTERS[options.index(right)], q.explanation.strip(),
                        sources)
