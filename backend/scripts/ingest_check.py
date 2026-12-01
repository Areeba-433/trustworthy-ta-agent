"""Run one file through ingestion and report what came out.

    python -m scripts.ingest_check path/to/file.pdf

Prints the status, the blocks per kind, the figures (and whether every one reached a chunk), the chunk sizes in
tokens (with how many chunks are under the chunker's minimum: too small to answer much) and the seconds per stage,
and saves parsed.json, chunks.json and a readable preview.md in data/ingestion/check_<file name>/.
Each stage's start, end, duration, counts and warnings are added to data/ingestion/measurements/ingest_runs_v1.csv
and the run's totals (blocks, chunks, figures, formulas, main stages' seconds) to ingest_summary_v1.csv beside it
(scripts/measurements.py; --csv for another stage file, --no-csv for none).
Exit code 0: ok or degraded; 1: failed.
Every owner measures real files the same way, so the numbers can go straight into the measurement notes.
"""
import argparse
import logging
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from app.ingestion.chunking.sections import MIN_TOKENS
from app.ingestion.contract import Chunk, ChunkedDocument, ParsedDocument
from app.ingestion.pipeline import ProcessResult, process
from app.ingestion.precheck import UnsupportedFileType
from app.ingestion.storage import record_stages, resource_dir, write_text_atomic
from scripts import measurements


def resource_id_for(path: Path) -> str:
    """'Data Structures (3rd ed).pdf' -> 'check_Data-Structures-3rd-ed-': safe as a folder name, same every run."""
    return "check_" + re.sub(r"[^A-Za-z0-9_-]+", "-", path.stem)[:50]


def citation(chunk: Chunk) -> str:
    """How an answer would cite the chunk: 'pp. 4–5', 'slide 3', '12:40–14:05', 'lines 10–24' or its headings."""
    loc = chunk.loc
    if loc.page is not None:
        return f"pp. {loc.page}–{loc.page_end}" if loc.page_end else f"p. {loc.page}"
    if loc.slide is not None:
        return f"slide {loc.slide}"
    if loc.t_start is not None:
        return f"{_clock(loc.t_start)}–{_clock(loc.t_end if loc.t_end is not None else loc.t_start)}"
    if loc.line_start is not None:
        end = loc.line_end if loc.line_end is not None else loc.line_start
        return f"lines {loc.line_start}–{end}" if end != loc.line_start else f"line {loc.line_start}"
    return " > ".join(chunk.heading_path[1:]) or chunk.heading_path[0]     # DOCX: the heading path is the citation


def _clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def figures_line(parsed: ParsedDocument, chunked: ChunkedDocument | None) -> str:
    """'figures: 12 (2 shown as [Figure]), 12 in chunks, 0 lost': the image check every owner runs after a change."""
    in_blocks = list(dict.fromkeys(b.figure_id for b in parsed.blocks if b.figure_id))
    if not in_blocks:
        return "figures: none"
    placeholders = sum(1 for b in parsed.blocks if b.kind == "figure")
    line = f"figures: {len(in_blocks)} ({placeholders} shown as [Figure])"
    if chunked is None:
        return line
    in_chunks = {f.rsplit(":", 1)[-1] for c in chunked.chunks for f in c.figure_ids}
    lost = [name for name in in_blocks if name not in in_chunks]
    missing = f" ({', '.join(lost)})" if lost else ""
    return f"{line}, {len(in_blocks) - len(lost)} in chunks, {len(lost)} lost{missing}"


def report(path: Path, result: ProcessResult, seconds: float) -> str:
    parsed, chunked = result.parsed, result.chunked
    kinds = Counter(b.kind for b in parsed.blocks)
    lines = [
        f"{path.name}: {parsed.source_type}, status {result.status}",
        f"warnings: {'; '.join(result.warnings) or 'none'}",
        f"blocks: {len(parsed.blocks)} ({', '.join(f'{kind} {n}' for kind, n in kinds.most_common()) or 'none'})",
        figures_line(parsed, chunked),
    ]
    if chunked:
        sizes = [c.token_count for c in chunked.chunks]
        lines.append(f"chunks: {len(sizes)} ({chunked.chunker}), tokens per chunk: "
                     f"min {min(sizes)}, median {statistics.median(sizes):g}, max {max(sizes)}, "
                     f"under {MIN_TOKENS}: {sum(size < MIN_TOKENS for size in sizes)}")
    stages = ", ".join(f"{name.removeprefix('dispatch_')} {secs:.2f}"
                       for name, secs in parsed.quality.seconds_taken.items())
    lines.append(f"seconds: {stages}, total {seconds:.2f}")
    return "\n".join(lines)


def preview(path: Path, chunked: ChunkedDocument) -> str:
    count = len(chunked.chunks)
    parts = [f"# {path.name}: {count} chunk{'' if count == 1 else 's'} ({chunked.chunker})"]
    for c in chunked.chunks:
        parts.append(f"## {c.chunk_id} · {citation(c)} · {c.token_count} tokens\n"
                     f"{' > '.join(c.heading_path)}\n\n{c.text}")
    return "\n\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one file through ingestion and report what came out.")
    parser.add_argument("file", type=Path, help="the file to check, e.g. data/books/dsa.pdf")
    parser.add_argument("--course", default="check", help="course id to use (default: check)")
    parser.add_argument("--csv", type=Path, help="add the stage measurements to this CSV instead of "
                                                 "data/ingestion/measurements/ingest_runs_v1.csv")
    parser.add_argument("--no-csv", action="store_true", help="do not record the stage measurements")
    args = parser.parse_args(argv)
    if not args.file.is_file():
        parser.error(f"no such file: {args.file}")

    resource_id = resource_id_for(args.file)
    catcher = measurements.WarningCatcher()
    logging.getLogger().addHandler(catcher)
    started, start = time.time(), time.perf_counter()
    try:
        with record_stages() as spans:
            result = process(args.file, resource_id, args.course)
    except UnsupportedFileType:
        parser.error(f"not a file type we ingest: {args.file.suffix or '(no extension)'}")
    finally:
        logging.getLogger().removeHandler(catcher)
    seconds, ended = time.perf_counter() - start, time.time()

    print(report(args.file, result, seconds))
    folder = resource_dir(resource_id)
    if result.chunked:
        write_text_atomic(folder / "preview.md", preview(args.file, result.chunked))
    print(f"saved in: {folder}")
    if not args.no_csv:
        csv_path = args.csv or measurements.default_path()
        rows = measurements.run_rows(args.file, result, spans, seconds, started, ended)
        measurements.append_rows(csv_path, rows)
        summary = csv_path.with_name(measurements.summary_path().name) if args.csv else measurements.summary_path()
        measurements.append_rows(summary, [measurements.summary_row(args.file, result, rows, spans)],
                                 measurements.SUMMARY_FIELDS)
        print(f"measurements: run {rows[0]['run_id']}: {len(rows)} stage rows added to {csv_path}, "
              f"1 row to {summary.name}")
    return 0 if result.status != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())