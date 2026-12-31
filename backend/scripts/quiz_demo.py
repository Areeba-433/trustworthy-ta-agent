"""Quiz demo: one file in, a checked multiple-choice quiz on a topic out, everything on this machine.

    python -m scripts.quiz_demo path/to/file.pdf --topic "pointers and dereferencing" -n 5
    python -m scripts.quiz_demo path/to/file.pdf --topic "const pointers" --kind fill_blank --difficulty hard

1. chunks: from ingest_check's last run on the file (data/ingestion/check_<name>/chunks.json), or ingestion now
2. index:  the chunks embedded with bge-m3 into ChromaDB (CHROMA_DIR); unchanged chunks are not embedded again
3. search: the k chunks of this file closest in meaning to the topic
4. quiz:   the local model (Ollama, OLLAMA_MODEL) writes the questions; code checks each one (generation/quiz.py)

Prints the quiz with each question's sources and saves it as JSON in data/generation/<resource id>/. One row of
measurements (seconds per step, tokens) is added to data/generation/quiz_runs_v2.csv for the testing report.
Exit code 0: at least one question kept; 1: none, or a step failed.
"""
import argparse
import json
import re
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.generation.llm import LLMError, Ollama
from app.generation.quiz import DIFFICULTIES, KINDS, MAX_QUESTIONS, Quiz, make_quiz
from app.ingestion.contract import ChunkedDocument
from app.ingestion.pipeline import process
from app.ingestion.storage import chunks_path, write_text_atomic
from app.retrieval import index
from app.retrieval.embedder import get_embedder
from scripts import measurements
from scripts.ingest_check import resource_id_for

RUN_FIELDS = ["run_started", "file_name", "chunker", "chunks", "topic", "kind", "difficulty", "model", "num_ctx",
              "chunks_given",
              "asked", "kept", "dropped", "embedded", "unchanged", "model_load_seconds", "index_seconds",
              "search_seconds", "llm_calls", "llm_seconds", "prompt_tokens", "output_tokens"]


def generation_dir() -> Path:
    return Path(settings.INGESTION_DATA_DIR).parent / "generation"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write a checked quiz on a topic from one file, with local models.")
    parser.add_argument("file", type=Path, help="the file, e.g. data/books/oop.pdf")
    parser.add_argument("--topic", required=True, help='what the quiz is about, e.g. "pointers and arrays"')
    parser.add_argument("-n", "--questions", type=int, default=5, help=f"questions to write, 1 to {MAX_QUESTIONS}")
    parser.add_argument("-k", "--chunks", type=int, default=6, help="chunks of material the model reads (default 6)")
    parser.add_argument("--kind", choices=KINDS, default="mcq", help="question type (default mcq)")
    parser.add_argument("--difficulty", choices=list(DIFFICULTIES), default="medium")
    parser.add_argument("--instructions", default="", help="the teacher's own instructions to the model")
    parser.add_argument("--fresh", action="store_true", help="run ingestion again even if chunks.json exists")
    args = parser.parse_args(argv)
    if not args.file.is_file():
        parser.error(f"no such file: {args.file}")
    if not 1 <= args.questions <= MAX_QUESTIONS:
        parser.error(f"--questions must be 1 to {MAX_QUESTIONS}")

    started = time.time()
    resource_id = resource_id_for(args.file)
    chunked = _chunks(args.file, resource_id, args.fresh)
    if chunked is None:
        return 1

    embedder = get_embedder()
    start = time.perf_counter()
    embedder.embed(["warm-up"])                         # loads the model: measured apart from the real work
    load_seconds = time.perf_counter() - start
    report = index.add_document(chunked, embedder)
    print(f"index: {report.embedded} embedded, {report.kept} unchanged, {report.removed} removed in "
          f"{report.seconds:.2f} s (model load {load_seconds:.2f} s; course {chunked.course_id}, "
          f"{settings.CHROMA_DIR})")

    start = time.perf_counter()
    hits = index.search(chunked.course_id, args.topic, embedder, k=args.chunks, resource_id=resource_id)
    search_seconds = time.perf_counter() - start
    print(f"search: {len(hits)} chunks for \"{args.topic}\" in {search_seconds:.2f} s")
    for number, hit in enumerate(hits, 1):
        print(f"  [{number}] {hit.cite} · {hit.heading or hit.title} · distance {hit.distance:.3f}")

    llm = Ollama()
    print(f"asking {llm.name} (local, Ollama) ...")
    try:
        quiz = make_quiz(args.topic, hits, llm, n=args.questions, kind=args.kind, difficulty=args.difficulty,
                         instructions=args.instructions)
    except LLMError as error:
        print(f"could not ask the model: {error}")
        return 1

    print(render(quiz))
    folder = generation_dir() / resource_id
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromtimestamp(started).strftime("%Y%m%d-%H%M%S")
    saved = folder / f"quiz-{_slug(args.topic)}-{stamp}.json"
    write_text_atomic(saved, json.dumps(asdict(quiz), ensure_ascii=False, indent=2))
    print(f"saved: {saved}")
    row = {"run_started": datetime.fromtimestamp(started).isoformat(timespec="seconds"),
           "file_name": args.file.name, "chunker": chunked.chunker, "chunks": len(chunked.chunks),
           "topic": args.topic, "kind": args.kind, "difficulty": args.difficulty, "model": quiz.model, "num_ctx": llm.num_ctx, "chunks_given": len(hits),
           "asked": args.questions, "kept": len(quiz.questions), "dropped": len(quiz.dropped),
           "embedded": report.embedded, "unchanged": report.kept, "model_load_seconds": f"{load_seconds:.3f}",
           "index_seconds": f"{report.seconds:.3f}", "search_seconds": f"{search_seconds:.3f}",
           "llm_calls": len(quiz.replies), "llm_seconds": f"{sum(r.seconds for r in quiz.replies):.3f}",
           "prompt_tokens": sum(r.prompt_tokens for r in quiz.replies),
           "output_tokens": sum(r.output_tokens for r in quiz.replies)}
    runs = generation_dir() / "quiz_runs_v2.csv"
    measurements.append_rows(runs, [row], RUN_FIELDS)
    print(f"measurements: 1 row added to {runs}")
    return 0 if quiz.questions else 1


def _chunks(path: Path, resource_id: str, fresh: bool) -> ChunkedDocument | None:
    saved = chunks_path(resource_id)
    if saved.exists() and not fresh:
        chunked = ChunkedDocument.model_validate_json(saved.read_text(encoding="utf-8"))
        print(f"{path.name}: {len(chunked.chunks)} chunks ({chunked.chunker}), from ingest_check's last run")
        return chunked
    start = time.perf_counter()
    result = process(path, resource_id, "check")
    if result.chunked is None:
        print(f"{path.name}: ingestion failed: {'; '.join(result.warnings)}")
        return None
    print(f"{path.name}: {len(result.chunked.chunks)} chunks ({result.chunked.chunker}), ingested now in "
          f"{time.perf_counter() - start:.2f} s")
    return result.chunked


def render(quiz: Quiz) -> str:
    calls = len(quiz.replies)
    usage = (f"model: {quiz.model}, {calls} call{'' if calls == 1 else 's'}, "
             f"{sum(r.prompt_tokens for r in quiz.replies):,} tokens in + "
             f"{sum(r.output_tokens for r in quiz.replies):,} out, {sum(r.seconds for r in quiz.replies):.2f} s")
    lines = [usage, "", f"Quiz: {quiz.topic} ({len(quiz.questions)} questions kept, {len(quiz.dropped)} dropped)"]
    for number, q in enumerate(quiz.questions, 1):
        lines += ["", f"{number}. {q.question}"]
        if q.kind == "mcq":
            lines += [f"   {letter}. {option}" for letter, option in zip("ABCD", q.options)]
        lines.append(f"   Answer: {q.answer}." + (f" {q.explanation}" if q.explanation else ""))
        lines += [f"   - {point}" for point in q.key_points]
        lines.append("   Sources: " + "; ".join(f"{s.cite} ({s.heading or s.title})" for s in q.sources))
    if quiz.dropped:
        lines += ["", "Dropped by the checks:"] + [f"  - {reason}" for reason in quiz.dropped]
    return "\n".join(lines)


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-").lower()[:40] or "quiz"


if __name__ == "__main__":
    raise SystemExit(main())
