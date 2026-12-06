"""Measurements of ingest_check runs, for the testing report. Two CSV files, both only ever added to:

    python -m scripts.ingest_check path/to/book.pdf  -> data/ingestion/measurements/ingest_runs_v1.csv
                                                        one row per stage of the run (when, how long, counts)
                                                     -> data/ingestion/measurements/ingest_summary_v1.csv
                                                        one row per run: blocks, chunks, figures, formulas,
                                                        the main stages' seconds (the comparison table's row)

Every number is measured, none estimated: the stages are the Timer stages the code already has (the dispatcher's
hash, precheck and load; each loader's own steps; the chunker), recorded with storage.record_stages() while
ingest_check runs. Each row has the stage's real start and end time, its duration, the stage it ran within, the
tool it used, whether it failed, the counts it reported (note_stage) and the warnings logged while it ran. A last
row, "total", is the whole run as ingest_check timed it.

The file only grows: a run never rewrites earlier rows. If the columns ever change, SCHEMA goes up and the rows go
to a new file (ingest_runs_v2.csv), so old and new rows never mix. The file is under data/, which git ignores.

Stages that do not exist in the code yet (embedding, ChromaDB) have no rows: when they are written with a Timer
stage, they are recorded with no change here. Nothing in ingestion retries today, so retries is 0 on every row;
the column is there for the API steps that will.
"""
import csv
import json
import logging
import os
import platform
import statistics
import subprocess
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path

from app.core.config import settings
from app.ingestion.chunking.sections import MIN_TOKENS
from app.ingestion.storage import StageSpan, data_dir, running_stage

SCHEMA = 1
FIELDS = ["run_id", "run_started", "file_name", "file_sha256", "source_type", "units_total", "run_status",
          "stage", "parent_stage", "depth", "tool", "started_at", "ended_at", "seconds", "stage_status", "retries",
          "from_cache", "counts", "warnings", "error",
          "formula_ocr", "docling_version", "chunker", "code_commit", "python", "machine"]
SUMMARY_FIELDS = ["run_id", "run_started", "file_name", "file_sha256", "source_type", "file_mb", "units_total",
                  "status", "warnings", "blocks", "blocks_by_kind", "chars_total",
                  "figures", "figures_as_placeholder", "figures_in_chunks", "figures_lost",
                  "chunks", "chunker", "tokens_min", "tokens_median", "tokens_max", "chunks_under_min_tokens",
                  "docling_from_cache", "docling_seconds", "blocks_seconds", "load_seconds", "chunk_seconds",
                  "formula_reader", "display_formulas", "formulas_plain", "formulas_sent", "formulas_from_cache",
                  "formulas_read", "formulas_not_read", "formulas_seconds", "mathpix_api_seconds",
                  "total_seconds", "log_warnings", "formula_ocr", "docling_version", "code_commit", "python",
                  "machine"]
_MAX_WARNINGS = 20          # per stage: Docling can log the same warning hundreds of times
_LOCAL = "local rules"
_DOCLING_STAGES = ("docling", "docx_convert")


def default_path() -> Path:
    return data_dir() / "measurements" / f"ingest_runs_v{SCHEMA}.csv"


def summary_path() -> Path:
    return data_dir() / "measurements" / f"ingest_summary_v{SCHEMA}.csv"


class WarningCatcher(logging.Handler):
    """While installed, every warning or error logged goes to the stage running at that moment."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.echo = not logging.getLogger().handlers     # nobody else prints them: keep printing them as before

    def emit(self, record: logging.LogRecord) -> None:
        span = running_stage()
        if span is not None:
            if len(span.warnings) < _MAX_WARNINGS:
                span.warnings.append(f"{record.levelname} {record.name}: {record.getMessage()}"[:300])
            else:
                span.details["warnings_not_kept"] = span.details.get("warnings_not_kept", 0) + 1
        if self.echo and logging.lastResort is not None:
            logging.lastResort.handle(record)


def run_rows(path: Path, result, spans: list[StageSpan], seconds: float, started: float, ended: float) -> list[dict]:
    """The rows of one run: one per recorded stage, in the order they started, then the total."""
    parsed, chunked = result.parsed, result.chunked
    docling_version = parsed.parser_version if parsed.parser == "docling" else ""
    chunker = chunked.chunker if chunked else ""
    run = {"run_id": f"{datetime.fromtimestamp(started):%Y%m%dT%H%M%S}-{parsed.file_sha256[:8]}-{uuid.uuid4().hex[:4]}",
           "run_started": _clock(started), "file_name": path.name, "file_sha256": parsed.file_sha256,
           "source_type": parsed.source_type, "units_total": parsed.quality.units_total,
           "run_status": result.status, "formula_ocr": settings.FORMULA_OCR, "docling_version": docling_version,
           "chunker": chunker, **_machine()}
    rows = []
    for span in spans:
        details = dict(span.details)
        from_cache = details.pop("docling_from_cache", None)
        if span.stage == "load":
            details["blocks"] = len(parsed.blocks)
        if span.stage == "chunk" and chunked:
            details.update(_chunk_counts(chunked))
        rows.append({**run, "stage": span.stage, "parent_stage": span.parent, "depth": span.depth,
                     "tool": _tool(span, from_cache, docling_version, chunker, parsed.source_type),
                     "started_at": _clock(span.started), "ended_at": _clock(span.ended),
                     "seconds": f"{span.seconds:.4f}", "stage_status": "failed" if span.error else "ok", "retries": 0,
                     "from_cache": "" if from_cache is None else ("yes" if from_cache else "no"),
                     "counts": json.dumps(details, sort_keys=True) if details else "",
                     "warnings": " | ".join(span.warnings), "error": span.error})
    figures = {b.figure_id for b in parsed.blocks if b.figure_id}
    total = {"units_total": parsed.quality.units_total, "chars_total": parsed.quality.chars_total,
             "blocks": len(parsed.blocks), "figures": len(figures), "stages_recorded": len(spans)}
    if chunked:
        total["chunks"] = len(chunked.chunks)
    rows.append({**run, "stage": "total", "parent_stage": "", "depth": 0, "tool": "ingest_check",
                 "started_at": _clock(started), "ended_at": _clock(ended), "seconds": f"{seconds:.4f}",
                 "stage_status": result.status, "retries": 0, "from_cache": "",
                 "counts": json.dumps(total, sort_keys=True), "warnings": " | ".join(result.warnings), "error": ""})
    return rows


def summary_row(path: Path, result, stage_rows: list[dict], spans: list[StageSpan]) -> dict:
    """The run in one row: what ingest_check prints, plus the main stages' seconds, as columns."""
    parsed, chunked = result.parsed, result.chunked
    total = stage_rows[-1]
    kinds = Counter(b.kind for b in parsed.blocks)
    figures = list(dict.fromkeys(b.figure_id for b in parsed.blocks if b.figure_id))
    in_chunks = {f.rsplit(":", 1)[-1] for c in chunked.chunks for f in c.figure_ids} if chunked else set()
    sizes = [c.token_count for c in chunked.chunks] if chunked else []
    seconds = Counter()
    for span in spans:
        seconds[span.stage] += span.seconds
    docling = [s for s in spans if s.stage in _DOCLING_STAGES]
    formulas = next((s.details for s in spans if s.stage == "formulas"), {})
    row = {key: total[key] for key in ("run_id", "run_started", "file_name", "file_sha256", "source_type",
                                       "units_total", "formula_ocr", "docling_version", "chunker", "code_commit",
                                       "python", "machine")}
    row.update({
        "file_mb": f"{path.stat().st_size / 1_048_576:.2f}" if path.exists() else "",
        "status": result.status, "warnings": total["warnings"], "blocks": len(parsed.blocks),
        "blocks_by_kind": "; ".join(f"{kind} {n}" for kind, n in kinds.most_common()),
        "chars_total": parsed.quality.chars_total,
        "figures": len(figures), "figures_as_placeholder": kinds.get("figure", 0),
        "figures_in_chunks": sum(1 for f in figures if f in in_chunks) if chunked else "",
        "figures_lost": sum(1 for f in figures if f not in in_chunks) if chunked else "",
        "chunks": len(sizes) if chunked else "",
        "tokens_min": min(sizes) if sizes else "", "tokens_median": statistics.median(sizes) if sizes else "",
        "tokens_max": max(sizes) if sizes else "",
        "chunks_under_min_tokens": sum(size < MIN_TOKENS for size in sizes) if chunked else "",
        "docling_from_cache": ("yes" if docling[0].details.get("docling_from_cache") else "no") if docling else "",
        "docling_seconds": _secs(sum(s.seconds for s in docling)) if docling else "",
        "blocks_seconds": _secs(seconds["blocks"]) if "blocks" in seconds else "",
        "load_seconds": _secs(seconds["load"]) if "load" in seconds else "",
        "chunk_seconds": _secs(seconds["chunk"]) if "chunk" in seconds else "",
        "formula_reader": formulas.get("reader", ""), "display_formulas": formulas.get("display_formulas", ""),
        "formulas_plain": formulas.get("plain", ""), "formulas_sent": formulas.get("api_calls", ""),
        "formulas_from_cache": formulas.get("answers_from_cache", ""), "formulas_read": formulas.get("read", ""),
        "formulas_not_read": formulas.get("not_read", ""),
        "formulas_seconds": _secs(seconds["formulas"]) if "formulas" in seconds else "",
        "mathpix_api_seconds": formulas.get("api_seconds", ""),
        "total_seconds": total["seconds"], "log_warnings": sum(len(s.warnings) for s in spans),
    })
    return row


def append_rows(csv_path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    """Add the rows at the end; a new file gets the header first (with a BOM, so Excel reads it as UTF-8)."""
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    new = not csv_path.exists() or csv_path.stat().st_size == 0
    with csv_path.open("a", newline="", encoding="utf-8-sig" if new else "utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=fields or FIELDS)
        if new:
            writer.writeheader()
        writer.writerows(rows)


def _tool(span: StageSpan, from_cache: bool | None, docling_version: str, chunker: str, source_type: str) -> str:
    if from_cache is not None:                            # the stage that called Docling (converter.convert)
        return "Docling result from cache (JSON)" if from_cache else f"Docling {docling_version}"
    if span.stage == "formulas":
        reader, calls = span.details.get("reader", "off"), span.details.get("api_calls", 0)
        if reader == "off":
            return "none (FORMULA_OCR off)"
        if reader == "omml":                              # PPTX/DOCX equations: the file's own math, no API, no cache
            return "OMML in the file"
        return f"{reader} v3/text API" if calls else f"{reader} answers from cache"
    if span.stage == "chunk":
        return chunker or "chunker"
    if span.stage == "load":
        return f"{source_type} loader"
    if span.stage == "hash":
        return "sha256"
    if span.stage == "scripts":
        return "pypdfium2 + rules"
    return _LOCAL


def _chunk_counts(chunked) -> dict:
    sizes = [c.token_count for c in chunked.chunks]
    if not sizes:
        return {"chunks": 0}
    return {"chunks": len(sizes), "tokens_min": min(sizes), "tokens_median": statistics.median(sizes),
            "tokens_max": max(sizes)}


def _secs(seconds: float) -> str:
    return f"{seconds:.3f}"


def _clock(seconds: float) -> str:
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="milliseconds") if seconds else ""


_MACHINE: dict | None = None


def _machine() -> dict:
    """Which code and which computer made the numbers: a run on old code or another laptop is not comparable."""
    global _MACHINE
    if _MACHINE is None:
        _MACHINE = {"code_commit": _commit(), "python": platform.python_version(),
                    "machine": f"{platform.system()} {platform.release()}, {platform.machine()}, "
                               f"{os.cpu_count()} CPUs"}
    return _MACHINE


def _commit() -> str:
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], capture_output=True,
                               text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    if head.returncode != 0:
        return ""
    return head.stdout.strip() + ("+changes" if dirty.stdout.strip() else "")
