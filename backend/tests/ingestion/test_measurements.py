"""Stage measurements: storage.record_stages() and the CSV that ingest_check adds every run to."""
import csv
import json
import logging
import time

import pytest

from app.ingestion.storage import StageSpan, Timer, note_stage, record_stages, running_stage
from scripts import ingest_check, measurements


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_outside_a_recording_the_timer_works_as_before_and_keeps_nothing_else():
    timer = Timer()
    with timer("parse"):
        note_stage(blocks=3)                 # no recording: nothing to keep it in, and no error
        assert running_stage() is None
    assert set(timer.seconds) == {"parse"}


def test_every_stage_is_kept_with_its_start_end_and_the_stage_it_ran_in():
    outer, inner = Timer(), Timer()          # the dispatcher's timer and a loader's timer
    with record_stages() as spans:
        with outer("load"):
            with inner("docling"):
                time.sleep(0.01)
            with inner("scripts"):
                pass
        with outer("chunk"):
            pass
    assert [(s.stage, s.parent, s.depth) for s in spans] == [
        ("load", "", 0), ("docling", "load", 1), ("scripts", "load", 1), ("chunk", "", 0)]
    load, docling = spans[0], spans[1]
    assert load.started <= docling.started <= docling.ended <= load.ended
    assert docling.seconds >= 0.01 and load.seconds >= docling.seconds


def test_a_stage_that_raises_is_kept_as_failed_and_the_error_still_goes_up():
    timer = Timer()
    with record_stages() as spans:
        with pytest.raises(ValueError):
            with timer("blocks"):
                raise ValueError("bad block")
    assert spans[0].error == "ValueError" and spans[0].ended >= spans[0].started


def test_counts_go_to_the_innermost_stage_running():
    timer = Timer()
    with record_stages() as spans:
        with timer("load"):
            with timer("formulas"):
                note_stage(sent=181, read=166)
    assert spans[0].details == {} and spans[1].details == {"sent": 181, "read": 166}


def test_warnings_logged_during_a_stage_are_kept_with_it():
    catcher, timer, log = measurements.WarningCatcher(), Timer(), logging.getLogger("test.measurements")
    catcher.echo = False
    logging.getLogger().addHandler(catcher)
    try:
        with record_stages() as spans:
            with timer("docling"):
                log.warning("table cells dropped")
                log.info("not a warning")
    finally:
        logging.getLogger().removeHandler(catcher)
    assert spans[0].warnings == ["WARNING test.measurements: table cells dropped"]


def test_a_run_adds_rows_and_never_rewrites_earlier_ones(scanned_pdf, data_dir):
    """A refused file stops before Docling, so this runs anywhere: hash, precheck, then the total."""
    assert ingest_check.main([str(scanned_pdf)]) == 1
    first = _rows(measurements.default_path())
    assert [r["stage"] for r in first] == ["hash", "precheck", "total"]
    assert {r["run_status"] for r in first} == {"failed"} and first[-1]["tool"] == "ingest_check"
    assert all(r["started_at"] <= r["ended_at"] and float(r["seconds"]) >= 0 for r in first)
    assert json.loads(first[-1]["counts"])["stages_recorded"] == 2

    assert ingest_check.main([str(scanned_pdf)]) == 1
    both = _rows(measurements.default_path())
    assert both[:3] == first and len(both) == 6
    assert len({r["run_id"] for r in both}) == 2


def test_each_run_also_adds_one_summary_row(scanned_pdf, data_dir):
    ingest_check.main([str(scanned_pdf)])
    ingest_check.main([str(scanned_pdf)])
    stage_rows, summary = _rows(measurements.default_path()), _rows(measurements.summary_path())
    assert len(summary) == 2 and [r["run_id"] for r in summary] == list(dict.fromkeys(r["run_id"] for r in stage_rows))
    first = summary[0]
    assert first["status"] == "failed" and first["blocks"] == "0" and first["chunks"] == ""
    assert first["total_seconds"] == stage_rows[2]["seconds"] and float(first["file_mb"]) > 0
    assert list(first) == measurements.SUMMARY_FIELDS


def test_no_csv_records_nothing(scanned_pdf, data_dir):
    ingest_check.main([str(scanned_pdf), "--no-csv"])
    assert not measurements.default_path().exists() and not measurements.summary_path().exists()


def test_a_good_file_has_a_row_per_stage_and_the_second_run_reads_docling_s_cache(digital_pdf, data_dir, monkeypatch,
                                                                                  fake_docling_pdf, word_tokens):
    """Unit tests never run Docling (conftest's fake_docling_pdf), so the fake says what converter.convert() says:
    a miss on the first run, a hit on the second. The real converter's flag shows in a real ingest_check run."""
    from app.ingestion.loaders import pdf

    hits = iter([False, True])

    def convert(path, source_type, file_sha256=None):
        note_stage(docling_from_cache=next(hits))
        return fake_docling_pdf(path, source_type, file_sha256)

    monkeypatch.setattr(pdf, "convert", convert)
    ingest_check.main([str(digital_pdf)])
    ingest_check.main([str(digital_pdf)])
    rows = _rows(measurements.default_path())
    runs = [[r for r in rows if r["run_id"] == run] for run in dict.fromkeys(r["run_id"] for r in rows)]
    stages = [r["stage"] for r in runs[0]]
    assert stages[:3] == ["hash", "precheck", "load"] and stages[-2:] == ["chunk", "total"]
    docling = [[r for r in run if r["parent_stage"] == "load" and r["from_cache"]][0] for run in runs]
    assert [d["from_cache"] for d in docling] == ["no", "yes"]
    chunk = [r for r in runs[0] if r["stage"] == "chunk"][0]
    assert chunk["tool"] == "pdf-sections/4" and json.loads(chunk["counts"])["chunks"] == 1
    summary = _rows(measurements.summary_path())
    assert [r["docling_from_cache"] for r in summary] == ["no", "yes"]
    assert summary[0]["chunks"] == "1" and int(summary[0]["blocks"]) > 0 and summary[0]["blocks_by_kind"]


@pytest.mark.parametrize(("details", "tool"), [
    ({}, "none (FORMULA_OCR off)"),
    ({"reader": "mathpix", "api_calls": 3}, "mathpix v3/text API"),
    ({"reader": "mathpix", "api_calls": 0}, "mathpix answers from cache"),
    ({"reader": "omml", "api_calls": 0}, "OMML in the file"),     # PPTX equations: never sent, never cached
])
def test_the_formulas_stage_names_the_tool_that_really_read_them(details, tool):
    span = StageSpan(stage="formulas", parent="load", depth=1, started=0.0, details=details)
    assert measurements._tool(span, None, "2.134.0", "pptx-slides/4", "pptx") == tool
