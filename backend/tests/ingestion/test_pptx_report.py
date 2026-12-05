"""scripts/pptx_report.py on fixture decks: a row per deck with the right counts, each deck's preview.md, and never
a word from a deck in what it prints. count_tokens() counts words here; every deck is built in code."""
import csv
import hashlib

import pytest

from scripts import pptx_report
from tests.ingestion.pptx_fixtures import all_texts, write_deck

DECKS = ["equations", "cards", "title_bullets"]


def test_every_deck_gets_a_row_a_preview_and_no_text_is_printed(tmp_path, data_dir, word_tokens, capsys):
    folder = tmp_path / "decks"
    sha = {name: hashlib.sha256(write_deck(name, folder).read_bytes()).hexdigest()[:12] for name in DECKS}
    (folder / "~$equations.pptx").write_bytes(b"PowerPoint's lock file, left while a deck is open")

    assert pptx_report.main([str(folder)]) == 0
    printed = capsys.readouterr().out
    assert not [text for text in all_texts() if text in printed]
    assert all(f"  {key}: 0  ok" in printed for key in pptx_report.SHOULD_BE_ZERO)
    with pptx_report.report_path().open(encoding="utf-8-sig") as report:
        rows = {row["deck"]: row for row in csv.DictReader(report)}
    assert sorted(rows) == sorted(sha.values())                      # the lock file is no deck
    assert all((data_dir / f"check_{name}" / "preview.md").is_file() for name in DECKS)

    equations, cards = rows[sha["equations"]], rows[sha["cards"]]
    assert {key: equations[key] for key in ("slides", "equation_boxes", "equations", "formulas", "formulas_latex",
                                            "formula_text_leftovers", "unknown", "slides_without_chunk")} == {
        "slides": "9", "equation_boxes": "8", "equations": "9", "formulas": "8", "formulas_latex": "7",
        "formula_text_leftovers": "0", "unknown": "0", "slides_without_chunk": "0"}
    assert (cards["slides_with_cards"], cards["slides_across_cards"]) == ("3", "0")


def test_a_folder_without_decks_is_an_error(tmp_path, data_dir, capsys):
    with pytest.raises(SystemExit) as stop:
        pptx_report.main([str(tmp_path)])
    assert stop.value.code == 2 and "no .pptx files" in capsys.readouterr().err