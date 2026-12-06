"""read_formulas(): display formulas with stacked parts are read from their picture, by a stand-in for Mathpix.

The test page prints a display fraction the way books do: S = then 1 over 1 - A, the two parts on their own lines.
"""
import io

import pytest
from docling_core.types.doc import BoundingBox, CoordOrigin, DocItemLabel, DoclingDocument, ProvenanceItem, Size
from PIL import Image

from app.ingestion import messages
from app.ingestion.contract import Block, Location
from app.ingestion.mathpix import FormulaReadError, NotAFormula, ReaderUnavailable
from app.ingestion.pdf_formulas import _read, _settled, read_cached, read_formulas
from app.ingestion.pdf_math import UNNAMED
from conftest import write_pdf

FRACTION = ("BT /F1 12 Tf {x} {y} Td (S =) Tj ET BT /F1 12 Tf {x1} {y1} Td (1) Tj ET "
            "BT /F1 12 Tf {x2} {y2} Td (1 - A) Tj ET")
ONE_LINE = "BT /F1 12 Tf {x} {y} Td (S - AS = 1) Tj ET"
BOX = (70, 685, 150, 722)          # Docling's box around either, from the visible page's bottom-left corner


class FakeReader:
    """Answers in turn, as Mathpix would; an exception is raised instead of answered."""
    name = "fake"

    def __init__(self, *answers):
        self.answers, self.pictures = list(answers), []

    def read(self, png: bytes) -> str:
        self.pictures.append(png)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _page(tmp_path, *formulas: str, corner=(0, 0)):
    """One page, each formula 60 points under the one before; the page may start at `corner`."""
    dx, dy = corner
    content = " ".join(f.format(x=72 + dx, y=700 - 60 * n + dy, x1=102 + dx, y1=708 - 60 * n + dy,
                                x2=96 + dx, y2=690 - 60 * n + dy) for n, f in enumerate(formulas))
    return write_pdf(tmp_path / "book.pdf", [content], fonts=("Times-Roman",),
                     mediabox=(dx, dy, 595 + dx, 842 + dy))


def _blocks(texts: list[str], kind: str = "formula") -> tuple[list[Block], DoclingDocument]:
    doc = DoclingDocument(name="book")
    doc.add_page(page_no=1, size=Size(width=595, height=842))
    blocks = []
    for n, text in enumerate(texts):
        l, b, r, t = BOX
        box = BoundingBox(l=l, b=b - 60 * n, r=r, t=t - 60 * n, coord_origin=CoordOrigin.BOTTOMLEFT)
        item = doc.add_text(DocItemLabel.FORMULA, text="", orig=text,
                            prov=ProvenanceItem(page_no=1, charspan=(0, 0), bbox=box))
        blocks.append(Block(seq=n, kind=kind, text=text, heading_path=["Book"], loc=Location(page=1),
                            extra={"ref": item.self_ref}))
    return blocks, doc


def test_a_formula_with_stacked_parts_is_read_and_written_in_plain_notation(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A"])
    reader = FakeReader(r"S=\frac{1}{1-A}")
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), reader)
    assert out[0].text == "S = 1/(1 - A)"
    assert out[0].extra == {"ref": blocks[0].extra["ref"], "latex": r"S=\frac{1}{1-A}", "formula_from": "fake"}
    assert reader.pictures[0].startswith(b"\x89PNG") and notes == []


def test_a_formula_on_one_line_at_one_size_is_not_sent(tmp_path, data_dir):
    blocks, doc = _blocks(["S - AS = 1"])
    reader = FakeReader()
    out, notes = read_formulas(blocks, doc, _page(tmp_path, ONE_LINE), reader)
    assert out == blocks and reader.pictures == [] and notes == []


def test_an_answer_whose_letters_differ_from_the_pdf_s_is_not_used(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A"])
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"5=\frac{1}{1-A}"))
    assert out == blocks and notes == [messages.formulas_not_read(1, 1)]


def test_the_pdf_s_own_characters_overrule_a_wrong_reading_by_docling(tmp_path, data_dir):
    """PF1.pdf page 96: Docling read 2πr as "2pr" (the symbol font's π sits where p is); pdfium reads π."""
    blocks, doc = _blocks(["5 = 1 1 - A"])
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"S=\frac{1}{1-A}"))
    assert out[0].text == "S = 1/(1 - A)" and notes == []


def test_docling_s_reading_is_a_second_chance(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - B"])
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"S=\frac{1}{1-B}"))
    assert out[0].text == "S = 1/(1 - B)" and notes == []


def test_a_character_the_pdf_does_not_name_stands_for_one_letter():
    assert _settled("Ω = 1", [f"{UNNAMED} = 1"]) == "Ω = 1"
    assert _settled("ΩΣ = 1", [f"{UNNAMED} = 1"]) is None          # one unnamed character, two letters
    assert _settled("Ω = 2", [f"{UNNAMED} = 1"]) is None           # the named ones must all be there


def test_the_equation_number_mathpix_leaves_out_is_written_back(tmp_path, data_dir):
    """The book numbers its equations, "(7.6)"; Mathpix reads the formula without the number (52 of 181 answers)."""
    blocks, doc = _blocks(["S = 1 1 - A (2.1)"])
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"S=\frac{1}{1-A}"))
    assert out[0].text == "S = 1/(1 - A) (2.1)" and notes == []


def test_a_number_is_written_back_only_when_it_is_all_that_differs(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A (2.1)"])
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"5=\frac{1}{1-A}"))
    assert out == blocks and notes == [messages.formulas_not_read(1, 1)]


def test_a_sentence_docling_called_code_keeps_its_text_without_a_note(tmp_path, data_dir):
    """Mathpix finds no single formula in a sentence (pages 71 and 251): nothing was lost, so no note."""
    blocks, doc = _blocks(["S = 1 1 - A"], kind="code")
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(NotAFormula("words")))
    assert out == blocks and notes == []


def test_a_picture_that_was_not_read_keeps_the_pdf_s_text(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A", "S = 1 1 - A"])
    reader = FakeReader(FormulaReadError("no answer"), r"S=\frac{1}{1-A}")
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION, FRACTION), reader)
    assert [b.text for b in out] == ["S = 1 1 - A", "S = 1/(1 - A)"]
    assert notes == [messages.formulas_not_read(1, 2)]


def test_a_refused_key_stops_the_reading_for_every_formula_after_it(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A", "S = 1 1 - A"])
    reader = FakeReader(ReaderUnavailable("HTTP 401"))
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION, FRACTION), reader)
    assert out == blocks and len(reader.pictures) == 1
    assert notes == [messages.formulas_not_read(2, 2)]


def test_the_same_picture_is_paid_for_once(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A"])
    path = _page(tmp_path, FRACTION)
    reader = FakeReader(r"S=\frac{1}{1-A}")
    read_formulas(blocks, doc, path, reader)
    out, _ = read_formulas(blocks, doc, path, reader)        # FakeReader has no second answer: it must not be asked
    assert out[0].text == "S = 1/(1 - A)" and len(reader.pictures) == 1


def test_with_no_reader_nothing_changes(tmp_path, data_dir):
    blocks, doc = _blocks(["S = 1 1 - A"])
    assert read_formulas(blocks, doc, _page(tmp_path, FRACTION), None) == (blocks, [])


@pytest.mark.parametrize("text, asked", [("S = 1 1 - A", True), ("int S = 1 1 - A;", False)])
def test_a_block_docling_called_code_is_read_only_when_it_has_no_sign_of_code(tmp_path, data_dir, text, asked):
    """The sum on DataStructures.pdf page 313 is labelled code; a listing line has ; { } or a keyword."""
    blocks, doc = _blocks([text], kind="code")
    reader = FakeReader(r"S=\frac{1}{1-A}")
    read_formulas(blocks, doc, _page(tmp_path, FRACTION), reader)
    assert bool(reader.pictures) == asked


def test_a_page_that_does_not_start_at_0_0_is_cut_where_docling_says(tmp_path, data_dir):
    """Docling measures from the visible page's corner, pdfium from the PDF's origin: here (54, 55)."""
    blocks, doc = _blocks(["S = 1 1 - A"])
    reader = FakeReader(r"S=\frac{1}{1-A}")
    out, _ = read_formulas(blocks, doc, _page(tmp_path, FRACTION, corner=(54, 55)), reader)
    picture = Image.open(io.BytesIO(reader.pictures[0])).convert("L")
    assert out[0].text == "S = 1/(1 - A)"
    assert picture.getextrema()[0] < 100          # dark pixels: the characters are in the cut, not blank page


def _pieces(texts_and_boxes) -> tuple[list[Block], DoclingDocument]:
    """Formula blocks with the boxes given (left, bottom, right, top from the page's bottom-left corner)."""
    doc = DoclingDocument(name="book")
    doc.add_page(page_no=1, size=Size(width=595, height=842))
    blocks = []
    for n, (text, (l, b, r, t)) in enumerate(texts_and_boxes):
        box = BoundingBox(l=l, b=b, r=r, t=t, coord_origin=CoordOrigin.BOTTOMLEFT)
        item = doc.add_text(DocItemLabel.FORMULA, text="", orig=text, prov=ProvenanceItem(page_no=1, charspan=(0, 0),
                                                                                       bbox=box))
        blocks.append(Block(seq=n, kind="formula", text=text, heading_path=["Book"], loc=Location(page=1),
                            extra={"ref": item.self_ref}))
    return blocks, doc


# DataStructures.pdf page 327: Docling cut one formula in two, the second box reaching up into the first
_TOP, _BOTTOM = (70, 700, 150, 722), (70, 685, 150, 705)       # both hold "S ="; "1 - A" is the bottom's only


def test_a_formula_docling_cut_into_pieces_is_read_once_as_one(tmp_path, data_dir):
    blocks, doc = _pieces([("S = 1", _TOP), ("1 - A", _BOTTOM)])
    blocks.append(Block(seq=2, kind="paragraph", text="So the sum is known.", heading_path=["Book"],
                        loc=Location(page=1)))
    reader = FakeReader(r"S=\frac{1}{1-A}")
    out, notes = read_formulas(blocks, doc, _page(tmp_path, FRACTION), reader)
    assert [(b.seq, b.text) for b in out] == [(0, "S = 1/(1 - A)"), (1, "So the sum is known.")]
    assert out[0].extra["merged_from"] == [blocks[0].extra["ref"], blocks[1].extra["ref"]]
    assert len(reader.pictures) == 1 and notes == []


def test_pieces_whose_answer_read_as_one_does_not_match_keep_their_texts(tmp_path, data_dir):
    blocks, doc = _pieces([("S = 1", _TOP), ("1 - A", _BOTTOM)])
    out, _ = read_formulas(blocks, doc, _page(tmp_path, FRACTION), FakeReader(r"5=\frac{1}{1-A}"))
    assert out == blocks                     # each piece alone has no stacked parts: it is not sent


def test_read_cached_asks_once_per_picture_and_the_old_private_name_still_works(data_dir):
    """The DOCX loader (PR #25) imports it: the same picture is never paid for twice, whatever file it came from."""
    reader = FakeReader(r"x^{2}")
    assert read_cached(reader, b"png bytes") == (r"x^{2}", False)
    assert read_cached(reader, b"png bytes") == (r"x^{2}", True)
    assert len(reader.pictures) == 1
    assert _read is read_cached
