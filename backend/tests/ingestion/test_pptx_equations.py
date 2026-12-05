"""Equations in PowerPoint text boxes (Step 1 of the formulas guide) on the script-made "equations" deck.

PowerPoint saves every text box holding an equation inside mc:AlternateContent, which python-pptx and so Docling
skip. The loader reads those paragraphs itself: an equation alone in its paragraph becomes a formula block in the
team's plain notation with its LaTeX in extra["latex"]; a paragraph of words and equations stays a paragraph with its
LaTeX in extra["inline_latex"]. Each block stands where its box stands on the slide. PowerPoint saves an equation's
letters as math-italic characters (𝑇, 𝑛): they are made plain before Docling's converter, which writes "\\mathit{T"
for them and never closes it. The few other forms the converter writes wrong (an arrow, a function with a base, a
binomial) are repaired. A box inside a group (a formula card) is carried out to the slide through the group.
No test reaches Mathpix. Every deck is built in code; no real course file is used.
"""
import hashlib
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.core.config import settings
from app.ingestion.cleaning.common import title_from_filename
from app.ingestion.contract import Block
from app.ingestion.loaders.pptx import Extraction, extract
from tests.ingestion.pptx_fixtures import EQUATION_AT, EQUATION_SLIDES, TEXTS, write_deck

SLIDE = {case: number for number, case in enumerate(EQUATION_SLIDES, start=1)}
TITLES, TEXT = TEXTS["equations"]["titles"], TEXTS["equations"]
LEFT, TOP, WIDTH, HEIGHT = EQUATION_AT
BOX = [LEFT, TOP, LEFT + WIDTH, TOP + HEIGHT]           # extra["emu_box"]: left, top, right, bottom in EMU
CARD_BOX = [1280160, 3474720, 5852160, 4572000]         # 1.4" in, 3.8" down, to 6.4" and 5": the card's units x 2
LATEX_KEYS = {"latex", "inline_latex", "formula_from"}
MATH_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"


@pytest.fixture(scope="module")
def deck_file(tmp_path_factory) -> Iterator[Path]:
    """The equations deck, written once; Docling's cache goes to a temporary folder for the whole module."""
    folder = tmp_path_factory.mktemp("equations")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "INGESTION_DATA_DIR", str(folder / "data"))
        patch.setattr(settings, "FORMULA_OCR", "off")   # module fixtures run before the autouse no_formula_reader
        yield write_deck("equations", folder / "decks")


@pytest.fixture(scope="module")
def extraction(deck_file) -> Extraction:
    return extract(deck_file, hashlib.sha256(deck_file.read_bytes()).hexdigest(), title_from_filename(deck_file.name))


def _on(extraction: Extraction, case: str, kind: str | None = None) -> list[Block]:
    return [b for b in extraction.blocks if b.loc.slide == SLIDE[case] and (kind is None or b.kind == kind)]


def _math_italic(text: str) -> bool:
    return any(0x1D400 <= ord(c) <= 0x1D7FF for c in text)


def _broken(latex: str) -> bool:
    """Math-italic left in, a brace never closed (\\{ and \\} are characters, a case split's brace, not groups), or a
    form the converter writes wrong: \\text{ \\textrightarrow }, \\genfrac, a function name without its backslash."""
    groups = re.sub(r"\\[{}]", "", latex)
    wrong = re.search(r"\\text\{\s*\\text|genfrac|(?<![\\A-Za-z])(?:log|ln|lim|max|min)_", latex)
    return "\\mathit" in latex or groups.count("{") != groups.count("}") or _math_italic(latex) or bool(wrong)


# ================================================================ the guide's tests 1 to 7, 6b, and a formula card

def test_an_equation_alone_becomes_one_formula_block_with_its_latex(extraction):         # 1
    [formula] = _on(extraction, "alone", "formula")
    assert (formula.text, formula.extra["latex"], formula.extra["formula_from"]) == (
        "(a + b)/c", "\\frac{a+b}{c}", "omml")
    assert formula.heading_path == [extraction.title, TITLES[0]]               # cited under its slide's title
    assert "inline_latex" not in formula.extra


def test_words_and_an_equation_stay_one_paragraph_with_inline_latex(extraction):       # 2
    [paragraph] = _on(extraction, "words", "paragraph")
    assert paragraph.text == f"{TEXT['lead']} c {TEXT['tail']}"
    assert (paragraph.extra["inline_latex"], paragraph.extra["formula_from"]) == (["c"], "omml")
    assert "latex" not in paragraph.extra and _on(extraction, "words", "formula") == []


def test_an_equation_box_is_read_where_it_stands_between_two_text_boxes(extraction):   # 3
    assert [(b.kind, b.text) for b in _on(extraction, "between")] == [
        ("heading", TITLES[2]), ("paragraph", TEXT["above"]), ("formula", "x^2"), ("paragraph", TEXT["below"])]


def test_each_equation_box_has_the_box_of_its_own_xml_not_of_its_id(extraction):       # 3, the place it comes from
    boxes = [b.extra.get("emu_box") for b in extraction.blocks
             if (b.kind == "formula" or "inline_latex" in b.extra) and b.loc.slide != SLIDE["in_group"]]
    assert boxes == [BOX] * 8           # on slide 3 the text box below has the same id (90), 1.5" lower


def test_an_equation_box_in_a_group_is_placed_through_the_group(extraction):           # a real deck's formula card
    assert [(b.kind, b.text) for b in _on(extraction, "in_group") if b.kind != "formula"] == [
        ("heading", TITLES[7]), ("paragraph", TEXT["card_above"]), ("paragraph", TEXT["card_below"])]
    assert [b.kind for b in _on(extraction, "in_group")] == ["heading", "paragraph", "formula", "paragraph"]
    [formula] = _on(extraction, "in_group", "formula")
    assert formula.extra["emu_box"] == CARD_BOX and formula.extra["formula_from"] == "omml"


def test_the_audit_counts_every_equation_box_as_extracted(extraction):                 # 4
    assert [e.bucket for e in extraction.coverage if e.slide == SLIDE["alone"]] == ["extracted", "extracted"]
    assert Counter(e.bucket for e in extraction.coverage) == Counter({"extracted": 22, "skipped:empty": 1})
    # 9 titles, 4 text boxes, 9 boxes inside mc:AlternateContent; the card's rectangle holds no text


def test_an_equation_on_a_hidden_slide_is_kept_and_marked_hidden(extraction):          # 5
    [formula] = _on(extraction, "hidden_slide", "formula")
    assert (formula.text, formula.extra["latex"], formula.extra["hidden"]) == (
        "(n(n + 1))/2", "\\frac{n\\left(n+1\\right)}{2}", True)


def test_an_equation_docling_cannot_convert_falls_back_to_linear_text(extraction):     # 6
    [formula] = _on(extraction, "no_props", "formula")
    assert formula.text == "(n+1)"                                   # linear_math(), its letters made plain first
    assert not LATEX_KEYS & formula.extra.keys()


def test_docling_really_raises_on_brackets_without_properties(deck_file):              # 6's premise
    from docling.backend.docx.latex.omml import oMath2Latex
    from pptx import Presentation

    slide = Presentation(str(deck_file)).slides[SLIDE["no_props"] - 1]
    [math] = slide._element.iter(f"{MATH_NS}oMath")
    with pytest.raises(KeyError):                    # if a new Docling stops raising, test 6 tests nothing: change it
        oMath2Latex(math)


def test_a_hidden_text_box_without_an_equation_becomes_a_paragraph(extraction):        # 7
    [paragraph] = _on(extraction, "hidden_box", "paragraph")
    assert paragraph.text == TEXT["hidden_box"]
    assert not LATEX_KEYS & paragraph.extra.keys()


def test_math_italic_letters_are_plain_in_the_text_and_the_latex(extraction):          # 6b
    [formula] = _on(extraction, "math_italic", "formula")
    latex = formula.extra["latex"]
    assert formula.text == "T(n) = aT(n/b) + Θ(n)"
    assert not _broken(latex) and "\\frac{n}{b}" in latex and "\\Theta" in latex


def test_forms_the_converter_writes_wrong_are_repaired(extraction):
    limit, binomial = _on(extraction, "converter_forms", "formula")
    assert (limit.text, binomial.text) == ("lim_(n→∞) log_2 n", "C(n, k)")
    assert "\\rightarrow" in limit.extra["latex"] and "\\log_{2}" in limit.extra["latex"]
    assert binomial.extra["latex"] == "\\binom{n}{k}"


@pytest.mark.parametrize(("written", "repaired"), [
    ("\\lim_{n \\text{ \\textrightarrow }  \\infty}", "\\lim_{n  \\rightarrow   \\infty}"),
    ("a \\text{ \\textperiodcentered } b", "a  \\cdot  b"),
    ("x \\text{ \\textsomething } y", "x \\text{ \\textsomething } y"),            # unknown: left as it is
    ("\\lfloor log_{2}n \\rfloor", "\\lfloor \\log_{2}n \\rfloor"),
    ("\\log_{2}n + \\max_{x}", "\\log_{2}n + \\max_{x}"),                     # already right
    ("blog_{2}", "blog_{2}"),                                               # part of a longer name: not a function
    ("\\left(\\genfrac{}{}{0pt}{}{n}{2}\\right)=1", "\\binom{n}{2}=1"),
    ("(\\genfrac{}{}{0pt}{}{n-1}{\\frac{k}{2}})", "\\binom{n-1}{\\frac{k}{2}}"),
    ("\\genfrac{}{}{0pt}{}{a}{b}", "{a \\atop b}"),                              # no brackets: a stack
    ("x \\in \\mathbb{R  y", "x \\in \\mathbb{R}  y"),
    ("\\mathbb{N}", "\\mathbb{N}"),
])
def test_repair_latex(written, repaired):
    from app.ingestion.loaders._pptx_shapes import repair_latex

    assert repair_latex(written) == repaired


# ================================================================ the whole deck

def test_no_text_or_latex_keeps_a_math_italic_letter_or_an_open_brace(extraction):
    latex = [b.extra["latex"] for b in extraction.blocks if "latex" in b.extra]
    latex += [x for b in extraction.blocks for x in b.extra.get("inline_latex", [])]
    assert len(latex) == 8                                           # 7 formulas and 1 inline equation
    assert [x for x in latex if _broken(x)] == []
    assert [b.seq for b in extraction.blocks if _math_italic(b.text)] == []


def test_the_equations_deck_in_numbers(extraction):
    assert Counter(b.kind for b in extraction.blocks) == Counter({"heading": 9, "formula": 8, "paragraph": 6})
    assert [b.seq for b in extraction.blocks] == list(range(len(extraction.blocks)))