"""Every PowerPoint deck in a folder through the whole pipeline: one numbers-only report row per deck, and each deck's
preview.md to read before a PR.

    python -m scripts.pptx_report data/decks
    python -m scripts.pptx_report data/decks --no-csv          # print only, write no CSV row

Per deck it runs what an upload runs (scripts/ingest_check.py does the same for one file), saves the chunks as
data/ingestion/check_<file name>/preview.md, adds one row to data/ingestion/measurements/pptx_report_v1.csv, and adds
the usual stage rows to ingest_runs_v1.csv and ingest_summary_v1.csv (scripts/measurements.py). Rows are added, never
replaced, so a run before a change and a run after it can be compared. The report names each deck by a short hash
and holds counts only, so it can be pasted; preview.md holds the slide text and stays on this computer.

What each quality column should read:
- unknown: shapes the coverage audit could not place: 0;
- equation_boxes / equations / formulas_latex: every equation text box read, every equation once (formula blocks
  plus equations inside paragraphs; compare with scripts/pptx_equations.py), and the formulas that have LaTeX;
- formula_text_leftovers: formula texts still holding a LaTeX command (a backslash word, "genfrac"): 0;
- slides_across_cards: slides whose reading order leaves a card (an empty rectangle behind text) and comes back: 0;
- slides_without_chunk: slides with text whose text reached no chunk: 0;
- figures_lost: figures in no chunk: 0;
- chunks_under_min: chunks under the chunker's minimum (MIN_TOKENS): a slide with a title and a line or two.
"""
from __future__ import annotations

import argparse
import hashlib
import logging
import re
import statistics
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from app.ingestion.chunking.sections import MIN_TOKENS
from app.ingestion.storage import data_dir, record_stages, resource_dir, write_text_atomic
from scripts import ingest_check, measurements

SCHEMA = 1
FIELDS = ["run_id", "run_started", "deck", "status", "warnings", "slides", "hidden_slides", "blocks", "headings",
          "paragraphs", "list_items", "formulas", "code", "tables", "figures", "chunks", "chunker", "tokens_min",
          "tokens_median", "tokens_max", "chunks_under_min", "slides_without_chunk", "shapes", "extracted",
          "skipped", "unknown", "equation_boxes", "equations", "formulas_latex", "formula_text_leftovers",
          "slides_with_cards", "slides_across_cards", "figures_lost", "load_seconds", "total_seconds",
          "code_commit"]
SHOWN = [("deck", "deck"), ("status", "status"), ("slides", "slides"), ("blocks", "blocks"), ("chunks", "chunks"),
         ("tokens_median", "median tok"), ("chunks_under_min", f"<{MIN_TOKENS}"),
         ("slides_without_chunk", "no chunk"), ("unknown", "unknown"), ("equations", "equations"),
         ("formulas_latex", "latex"), ("formula_text_leftovers", "leftovers"),
         ("slides_across_cards", "across cards"), ("figures_lost", "figs lost"), ("total_seconds", "seconds")]
SHOULD_BE_ZERO = ["unknown", "formula_text_leftovers", "slides_across_cards", "slides_without_chunk", "figures_lost"]
LEFTOVER = re.compile(r"\\[A-Za-z]|genfrac")


def report_path() -> Path:
    return data_dir() / "measurements" / f"pptx_report_v{SCHEMA}.csv"


def decks_in(folder: Path) -> list[Path]:
    """The folder's decks, PowerPoint's lock files (~$name.pptx, left while a deck is open) left out."""
    return sorted(p for p in folder.glob("*.pptx") if p.is_file() and not p.name.startswith("~$"))


def deck_row(path: Path, course: str = "check", csv: bool = True) -> dict:
    """Run one deck as an upload runs, save its preview.md, and count what came out (numbers only)."""
    from app.ingestion.cleaning.common import title_from_filename
    from app.ingestion.loaders import _pptx_layout as layout
    from app.ingestion.loaders.pptx import card_boxes, extract
    from app.ingestion.pipeline import process

    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    resource_id = ingest_check.resource_id_for(path)
    catcher = measurements.WarningCatcher()
    logging.getLogger().addHandler(catcher)
    started, start = time.time(), time.perf_counter()
    try:
        with record_stages() as spans:
            result = process(path, resource_id, course)
    finally:
        logging.getLogger().removeHandler(catcher)
    seconds, ended = time.perf_counter() - start, time.time()

    parsed, chunked = result.parsed, result.chunked
    kinds = Counter(b.kind for b in parsed.blocks)
    row: dict = {"run_started": datetime.fromtimestamp(started).astimezone().isoformat(timespec="seconds"),
                 "deck": sha[:12], "status": result.status, "warnings": len(result.warnings),
                 "blocks": len(parsed.blocks), "headings": kinds["heading"], "paragraphs": kinds["paragraph"],
                 "list_items": kinds["list_item"], "formulas": kinds["formula"], "code": kinds["code"],
                 "tables": kinds["table"], "figures": kinds["figure"],
                 "load_seconds": round(parsed.quality.seconds_taken.get("dispatch_load", 0.0), 3),
                 "total_seconds": round(seconds, 3)}
    if chunked:
        write_text_atomic(resource_dir(resource_id) / "preview.md", ingest_check.preview(path, chunked))
        sizes = [c.token_count for c in chunked.chunks]
        chunked_slides = {c.loc.slide for c in chunked.chunks}
        text_slides = {b.loc.slide for b in parsed.blocks if b.kind not in ("heading", "slide_notes")}
        figures = {b.figure_id for b in parsed.blocks if b.figure_id}
        in_chunks = {f.rsplit(":", 1)[-1] for c in chunked.chunks for f in c.figure_ids}
        row.update(chunks=len(sizes), chunker=chunked.chunker, tokens_min=min(sizes),
                   tokens_median=statistics.median(sizes), tokens_max=max(sizes),
                   chunks_under_min=sum(size < MIN_TOKENS for size in sizes),
                   slides_without_chunk=len(text_slides - chunked_slides),
                   figures_lost=len({f for f in figures if f not in in_chunks}))
    if result.status != "failed":                  # the deck again, from Docling's cache: shapes, audit, layout
        found = extract(path, sha, title_from_filename(path.name))
        buckets = Counter(e.bucket.split(":")[0] for e in found.coverage)
        formulas = [b for b in found.blocks if b.kind == "formula"]
        inline = [x for b in found.blocks for x in b.extra.get("inline_latex", [])]
        with_cards, across = _cards_read(found, layout, card_boxes(found.deck))
        row.update(slides=len(found.deck.slides), hidden_slides=len(found.deck.hidden_slides),
                   shapes=len(found.coverage), extracted=buckets["extracted"], skipped=buckets["skipped"],
                   unknown=buckets["unknown"],
                   equation_boxes=sum(s.has_equation and s.hidden_from_docling
                                      for slide in found.deck.slides for s in slide.shapes),
                   equations=len(formulas) + len(inline), formulas_latex=sum("latex" in b.extra for b in formulas),
                   formula_text_leftovers=sum(bool(LEFTOVER.search(b.text)) for b in found.blocks
                                              if b.extra.get("formula_from")),
                   slides_with_cards=with_cards, slides_across_cards=across)
    if csv:                                        # the team's stage and summary rows, as ingest_check adds them
        rows = measurements.run_rows(path, result, spans, seconds, started, ended)
        summary = measurements.summary_row(path, result, rows, spans)
        measurements.append_rows(measurements.default_path(), rows)
        measurements.append_rows(measurements.summary_path(), [summary], measurements.SUMMARY_FIELDS)
        row.update(run_id=summary["run_id"], code_commit=summary["code_commit"])
    return row


def _cards_read(found, layout, cards: dict) -> tuple[int, int]:
    """(slides with a card holding a block, slides whose reading order leaves a card and comes back to it)."""
    places = layout.Places(found.document)
    with_cards = across = 0
    for slide, here in layout.slides(found.blocks):
        size = places.size(slide)
        owners = [layout.card_of(box, cards.get(slide, []), size) if (box := places.of(b)) else None
                  for b in here if b.kind != "slide_notes"]
        runs = [card for i, card in enumerate(owners) if card is not None and (i == 0 or owners[i - 1] != card)]
        with_cards += bool(runs)
        across += len(runs) != len(set(runs))
    return with_cards, across


def table(rows: list[dict]) -> list[str]:
    """The rows as a table to paste (numbers and short hashes only), then a line per check that should read 0."""
    lines = [" | ".join(title for _, title in SHOWN)]
    lines += [" | ".join(str(row.get(key, "")) for key, _ in SHOWN) for row in rows]
    lines.append(f"\nall {len(rows)} decks: slides {sum(r.get('slides', 0) for r in rows)}, "
                 f"chunks {sum(r.get('chunks', 0) for r in rows)}, "
                 f"under {MIN_TOKENS} tokens {sum(r.get('chunks_under_min', 0) for r in rows)}, "
                 f"equations {sum(r.get('equations', 0) for r in rows)} "
                 f"(with LaTeX {sum(r.get('formulas_latex', 0) for r in rows)} of "
                 f"{sum(r.get('formulas', 0) for r in rows)} formula blocks)")
    for key in SHOULD_BE_ZERO:
        decks = [r["deck"] for r in rows if r.get(key)]
        lines.append(f"  {key}: {sum(r.get(key, 0) or 0 for r in rows)}"
                     + (f"  <- decks {', '.join(decks)}" if decks else "  ok"))
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report on every PowerPoint deck in a folder (numbers only).")
    parser.add_argument("folder", type=Path, help="a folder of .pptx files, e.g. data/decks")
    parser.add_argument("--course", default="check", help="course id to use (default: check)")
    parser.add_argument("--no-csv", action="store_true", help="print only: add no row to any CSV")
    args = parser.parse_args(argv)
    decks = decks_in(args.folder) if args.folder.is_dir() else []
    if not decks:
        parser.error(f"no .pptx files in {args.folder}")

    rows = []
    for path in decks:
        try:
            rows.append(deck_row(path, args.course, csv=not args.no_csv))
        except Exception as exc:                      # a broken deck: its type only, never its message
            rows.append({"deck": hashlib.sha256(path.read_bytes()).hexdigest()[:12],
                         "status": f"error {type(exc).__name__}"})
    print("\n".join(table(rows)))
    if not args.no_csv:
        measurements.append_rows(report_path(), rows, FIELDS)
        print(f"\n{len(rows)} rows added to {report_path()}")
    print(f"each deck's chunks: {data_dir() / 'check_<file name>' / 'preview.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())