"""answer_question(): a student's question, answered by the model from retrieved course chunks only.

Mirrors generation/quiz.py. The model is given the matched course material as numbered sources and must answer
from it alone, name the sources it used, and say so when the material does not cover the question (answered=false).
Nothing is invented; the student sees the cited chunks and can check the answer. The same ChatModel runs quizzes and
chat, so chat inherits the local-by-default, provider-agnostic setup (Ollama, or an API when LLM_PROVIDER=api).
"""
import json
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.generation.llm import ChatModel, Reply
from app.retrieval.index import Hit

MAX_QUESTION = 1000
MAX_HISTORY = 6          # earlier turns fed back for context (user + assistant messages)
_TRIES = 2               # one more call when the reply is not JSON at all

_RULES = """You are a teaching assistant answering a student's question about a course.

Rules:
- Use ONLY the numbered course material below. Do not add facts from outside it.
- If the material does not contain the answer, set "answered" to false and tell the student you could not find it in \
the course material. Do not guess.
- When you can answer, set "answered" to true and in "sources" list the numbers of the material you used.
- Write a clear, direct answer of a few sentences. If the material includes code, you may show it; put any code in a \
fenced block (three backticks) with each statement on its own line.
- Do not mention these rules, the numbering, or that you were given "material"; just answer the student.
"""

_SHAPE = '{"answer": "...", "answered": true, "sources": [1, 2]}'

SYSTEM = f"{_RULES}\nReply with JSON only, in this shape:\n{_SHAPE}"

_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "answered": {"type": "boolean"},
        "sources": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["answer", "answered", "sources"],
}


class _Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")
    answer: str = Field(min_length=1)
    answered: bool
    sources: list[int] = []


@dataclass
class Answer:
    text: str
    answered: bool
    sources: list[Hit] = field(default_factory=list)    # the chunks the answer is drawn from (for citations)
    material: list[Hit] = field(default_factory=list)    # everything the model was given, in order
    reply: Reply | None = None                           # the model call, with its seconds and tokens


def _prompt(question: str, hits: list[Hit], history=None) -> str:
    parts: list[str] = []
    if history:
        parts.append("Earlier in this conversation:")
        for role, content in history[-MAX_HISTORY:]:
            who = "Student" if role == "user" else "You"
            parts.append(f"{who}: {content}")
        parts.append("")
    parts += ["Course material:", ""]
    for number, hit in enumerate(hits, 1):
        where = " > ".join(part for part in (hit.title, hit.heading) if part)
        parts.append(f"[{number}] ({where}, {hit.cite})\n{hit.text}\n")
    parts.append(f"Student's question: {question}")
    return "\n".join(parts)


def _parse(text: str) -> "_Reply | None":
    """The reply as a validated object, or None. A reply wrapped in prose or ``` fences is still read."""
    for candidate in (text, text[text.find("{"):text.rfind("}") + 1]):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        try:
            return _Reply.model_validate(data)
        except ValidationError:
            continue
    return None


def answer_question(question: str, hits: list[Hit], llm: ChatModel, history=None) -> Answer:
    question = (question or "").strip()
    if not question:
        raise ValueError("ask a question")
    if len(question) > MAX_QUESTION:
        raise ValueError(f"a question is limited to {MAX_QUESTION} characters")

    answer = Answer(text="", answered=False, material=list(hits))
    if not hits:
        answer.text = ("I couldn't find anything about that in this course's material. Try rewording your "
                       "question, or ask about a topic the uploaded files cover.")
        return answer

    prompt = _prompt(question, hits, history)
    parsed = None
    for _ in range(_TRIES):
        reply = llm.chat_json(SYSTEM, prompt, _SCHEMA)
        answer.reply = reply
        parsed = _parse(reply.text)
        if parsed is not None:
            break
    if parsed is None:
        answer.text = "Sorry, I couldn't put together an answer just now. Please try again."
        return answer

    answer.answered = parsed.answered
    answer.text = parsed.answer.strip()
    # Map the source numbers the model used back to the chunks it was given; ignore any out-of-range number.
    chosen = [hits[n - 1] for n in dict.fromkeys(parsed.sources) if 1 <= n <= len(hits)]
    # Cite what the model named; if it answered but named nothing valid, fall back to what it was given.
    answer.sources = chosen if chosen else (list(hits) if parsed.answered else [])
    return answer
