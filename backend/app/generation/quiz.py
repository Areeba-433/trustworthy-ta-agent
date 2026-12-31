"""make_quiz(): quiz questions on a topic, written by the local model from retrieved chunks only, then checked by code
before anyone sees them.

Four kinds: "mcq" (four options, one right), "true_false" (a statement), "short_answer" (a model answer and the key
points a marker looks for) and "fill_blank" (a sentence with one key term taken out). The teacher also picks the
difficulty and can add instructions; those go to the model, under the rules, never instead of them.

The model gets the chunks as numbered sources and must name the ones each question comes from. Code keeps a question
only if it has the right shape for its kind and cites sources it was really given; a fill-in-the-blank answer must
also appear in the material it cites. Every dropped question is reported with its reason, so the teacher sees what was
thrown away and why. MCQ options are shuffled (the same way every run): small models put the right answer first.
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

KINDS = ("mcq", "true_false", "short_answer", "fill_blank")
KIND_NAMES = {"mcq": "multiple choice (4 options)", "true_false": "true or false",
              "short_answer": "short answer", "fill_blank": "fill in the blank"}
DIFFICULTIES = {"easy": "recall: definitions and facts the material states directly",
                "medium": "understanding: explain, compare or apply what the material says",
                "hard": "analysis: reason about code or examples, predict results, or combine two ideas"}
LETTERS = ("A", "B", "C", "D")
MAX_QUESTIONS = 15
MAX_INSTRUCTIONS = 1000
BLANK = "____"
_TRIES = 2                                        # one more call when the reply is not JSON at all
_LABEL = re.compile(r"^\s*\(?[A-Da-d][.):]\s+")   # "B) ", "(c) ", "D. " written in front of an option
_ANSWER = re.compile(r"^\s*\(?([A-Da-d])\b")
_BLANKS = re.compile(r"_{3,}")

_RULES = """You are a teaching assistant who writes quiz questions for university students.

Rules:
- Use ONLY the numbered course material the user gives you. Do not add facts from outside it.
- Every question must be answerable from that material. In "sources", list the numbers of the material it comes from.
- Do not ask about page numbers, slide numbers, headings, or the document itself.
- If the material is not enough for the number of questions asked, write fewer.
- Follow the teacher's instructions on focus and style, but never break these rules.
"""

_KIND_RULES = {
    "mcq": """- Each question has exactly 4 options. Exactly one is correct; the other three must be plausible but \
clearly wrong according to the material.
- "answer" is the letter of the correct option: A, B, C or D.
- "explanation" says in one or two sentences why the answer is right, using the material. Do not refer to options \
by their letter.""",
    "true_false": """- Each item is a statement that is either true or false according to the material. Write a mix \
of true and false statements.
- A false statement changes one important detail of something the material says, so it is clearly false, not unclear.
- "answer" is true or false.
- "explanation" says in one or two sentences what the material says.""",
    "short_answer": """- Each question asks for a short written answer of one to three sentences.
- "model_answer" is a complete, correct answer taken from the material.
- "key_points" lists 2 to 4 short points a marker should look for in a student's answer.""",
    "fill_blank": f"""- Each item is one sentence from the material, or close to it, with exactly one key term replaced \
by {BLANK} (four underscores).
- "answer" is the missing term, written exactly as in the material (one to four words). The sentence must not \
contain the answer anywhere else.
- "explanation" says in one sentence why that term is the answer.""",
}

_SHAPES = {
    "mcq": '{"questions": [{"question": "...", "options": ["...", "...", "...", "..."], "answer": "A", '
           '"explanation": "...", "sources": [1]}]}',
    "true_false": '{"questions": [{"statement": "...", "answer": true, "explanation": "...", "sources": [1]}]}',
    "short_answer": '{"questions": [{"question": "...", "model_answer": "...", "key_points": ["...", "..."], '
                    '"sources": [1]}]}',
    "fill_blank": f'{{"questions": [{{"sentence": "... {BLANK} ...", "answer": "...", "explanation": "...", '
                  f'"sources": [1]}}]}}',
}


def system_prompt(kind: str) -> str:
    return f"{_RULES}{_KIND_RULES[kind]}\n\nReply with JSON only, in this shape:\n{_SHAPES[kind]}"


SYSTEM = system_prompt("mcq")


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sources: list[int] = Field(min_length=1)


class _Mcq(_Base):
    question: str = Field(min_length=5)
    options: list[str] = Field(min_length=4, max_length=4)
    answer: Literal["A", "B", "C", "D"]
    explanation: str = Field(min_length=1)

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


class _TrueFalse(_Base):
    statement: str = Field(min_length=5)
    answer: bool
    explanation: str = Field(min_length=1)


class _Short(_Base):
    question: str = Field(min_length=5)
    model_answer: str = Field(min_length=5)
    key_points: list[str] = Field(min_length=1, max_length=6)

    @field_validator("key_points")
    @classmethod
    def _points(cls, points: list[str]) -> list[str]:
        cleaned = [point.strip(" -•\t") for point in points]
        if not all(cleaned):
            raise ValueError("a key point is empty")
        return cleaned


class _Blank(_Base):
    sentence: str = Field(min_length=10)
    answer: str = Field(min_length=1, max_length=60)
    explanation: str = Field(min_length=1)

    @field_validator("sentence")
    @classmethod
    def _one_blank(cls, sentence: str) -> str:
        if len(_BLANKS.findall(sentence)) != 1:
            raise ValueError(f"the sentence must have exactly one blank ({BLANK})")
        return _BLANKS.sub(BLANK, sentence.strip())

    @field_validator("answer")
    @classmethod
    def _short_answer(cls, answer: str) -> str:
        answer = answer.strip()
        if len(answer.split()) > 4:
            raise ValueError("the answer is longer than four words")
        return answer


_MODELS: dict[str, type[_Base]] = {"mcq": _Mcq, "true_false": _TrueFalse, "short_answer": _Short,
                                   "fill_blank": _Blank}
_SCHEMAS = {kind: {"type": "object", "properties": {"questions": {"type": "array", "items": model.model_json_schema()}},
                   "required": ["questions"]}
            for kind, model in _MODELS.items()}


@dataclass(frozen=True)
class QuizQuestion:
    question: str                   # the question, the true/false statement, or the sentence with ____ in it
    options: tuple[str, ...]        # MCQ: four; true/false: ("True", "False"); otherwise none
    answer: str                     # MCQ: "A" to "D"; true/false: "True" or "False"; otherwise the answer itself
    explanation: str
    sources: tuple[Hit, ...]        # the chunks it comes from: what the student can check it against
    kind: str = "mcq"
    key_points: tuple[str, ...] = ()    # short answer: what a marker looks for


@dataclass
class Quiz:
    topic: str
    model: str
    questions: list[QuizQuestion]
    dropped: list[str] = field(default_factory=list)     # "question 3: two options are the same"
    replies: list[Reply] = field(default_factory=list)   # every call to the model, with its seconds and tokens
    material: list[Hit] = field(default_factory=list)    # the chunks the model was given, in order
    kind: str = "mcq"
    difficulty: str = "medium"
    instructions: str = ""


def make_quiz(topic: str, hits: list[Hit], llm: ChatModel, n: int = 5, kind: str = "mcq",
              difficulty: str = "medium", instructions: str = "") -> Quiz:
    if not 1 <= n <= MAX_QUESTIONS:
        raise ValueError(f"ask for 1 to {MAX_QUESTIONS} questions, not {n}")
    if kind not in KINDS:
        raise ValueError(f"unknown quiz type {kind!r}: one of {', '.join(KINDS)}")
    if difficulty not in DIFFICULTIES:
        raise ValueError(f"unknown difficulty {difficulty!r}: one of {', '.join(DIFFICULTIES)}")
    instructions = instructions.strip()
    if len(instructions) > MAX_INSTRUCTIONS:
        raise ValueError(f"instructions are limited to {MAX_INSTRUCTIONS} characters")
    quiz = Quiz(topic, llm.name, [], material=list(hits), kind=kind, difficulty=difficulty, instructions=instructions)
    if not hits:
        quiz.dropped.append("no course material matched the topic, so no questions were written")
        return quiz
    prompt = _prompt(topic, hits, n, kind, difficulty, instructions)
    for _ in range(_TRIES):
        reply = llm.chat_json(system_prompt(kind), prompt, _SCHEMAS[kind])
        quiz.replies.append(reply)
        items = _items(reply.text)
        if items is not None:
            break
    else:
        quiz.dropped.append(f"the model's reply was not JSON with a list of questions ({_TRIES} tries)")
        return quiz
    quiz.questions, quiz.dropped = _check(items, hits, n, kind)
    return quiz


def make_mixed_quiz(topic: str, hits: list[Hit], llm: ChatModel, plan: list[tuple[str, int]],
                    difficulty: str = "medium", instructions: str = "") -> Quiz:
    """One quiz with several question types. plan is (kind, count) pairs; each type is written from the SAME
    retrieved material, then combined, so one retrieval serves them all and every question keeps its own kind."""
    if not plan:
        raise ValueError("choose at least one question type")
    kinds = [kind for kind, _ in plan]
    if len(set(kinds)) != len(kinds):
        raise ValueError("each question type can be chosen only once")
    label = kinds[0] if len(kinds) == 1 else "mixed"
    combined = Quiz(topic, llm.name, [], material=list(hits), kind=label, difficulty=difficulty,
                    instructions=instructions.strip())
    for kind, count in plan:
        one = make_quiz(topic, hits, llm, n=count, kind=kind, difficulty=difficulty, instructions=instructions)
        combined.questions.extend(one.questions)
        combined.dropped.extend(one.dropped)
        combined.replies.extend(one.replies)
    return combined



def _prompt(topic: str, hits: list[Hit], n: int, kind: str = "mcq", difficulty: str = "medium",
            instructions: str = "") -> str:
    parts = [f"Topic: {topic}", f"Question type: {KIND_NAMES[kind]}",
             f"Difficulty: {difficulty} ({DIFFICULTIES[difficulty]})",
             f"Write {n} question{'' if n == 1 else 's'}.", "",
             "Teacher's instructions:", instructions or "(none)", "", "Course material:", ""]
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


def _check(items: list, hits: list[Hit], n: int, kind: str = "mcq") -> tuple[list[QuizQuestion], list[str]]:
    kept: list[QuizQuestion] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for number, item in enumerate(items, 1):
        try:
            q = _MODELS[kind].model_validate(item)
        except ValidationError as error:
            first = error.errors()[0]
            where = ".".join(str(part) for part in first["loc"]) or "question"
            dropped.append(f"question {number}: {where}: {first['msg']}")
            continue
        outside = [s for s in q.sources if not 1 <= s <= len(hits)]
        if outside:
            dropped.append(f"question {number}: cites source {outside[0]}, but only 1 to {len(hits)} were given")
            continue
        sources = tuple(hits[s - 1] for s in dict.fromkeys(q.sources))
        problem = _problem(q, sources)
        key = " ".join(_text(q).casefold().split())
        if problem:
            dropped.append(f"question {number}: {problem}")
        elif key in seen:
            dropped.append(f"question {number}: the same question again")
        elif len(kept) == n:
            dropped.append(f"question {number}: more than the {n} asked for")
        else:
            seen.add(key)
            kept.append(_finished(q, sources, kind))
    return kept, dropped


def _text(q: _Base) -> str:
    return q.statement if isinstance(q, _TrueFalse) else q.sentence if isinstance(q, _Blank) else q.question


def _problem(q: _Base, sources: tuple[Hit, ...]) -> str | None:
    """Checks that need the material: a fill-in-the-blank answer must be in what it cites, and not in the sentence."""
    if isinstance(q, _Blank):
        answer = " ".join(q.answer.casefold().split())
        if answer in " ".join(q.sentence.casefold().split()):
            return "the sentence already contains the answer"
        if not any(answer in " ".join(s.text.casefold().split()) for s in sources):
            return f"the answer \"{q.answer}\" is not in the material it cites"
    return None


def _finished(q: _Base, sources: tuple[Hit, ...], kind: str) -> QuizQuestion:
    if isinstance(q, _Mcq):
        return _shuffled(q, sources)
    if isinstance(q, _TrueFalse):
        return QuizQuestion(q.statement.strip(), ("True", "False"), "True" if q.answer else "False",
                            q.explanation.strip(), sources, kind)
    if isinstance(q, _Short):
        return QuizQuestion(q.question.strip(), (), q.model_answer.strip(), "", sources, kind, tuple(q.key_points))
    return QuizQuestion(q.sentence, (), q.answer, q.explanation.strip(), sources, kind)


def _shuffled(q: _Mcq, sources: tuple[Hit, ...]) -> QuizQuestion:
    """The options in an order fixed by the question's text: the same quiz every run, the answer anywhere."""
    right = q.options[LETTERS.index(q.answer)]
    options = list(q.options)
    random.Random(hashlib.sha256(q.question.encode("utf-8")).digest()).shuffle(options)
    return QuizQuestion(q.question.strip(), tuple(options), LETTERS[options.index(right)], q.explanation.strip(),
                        sources, "mcq")
