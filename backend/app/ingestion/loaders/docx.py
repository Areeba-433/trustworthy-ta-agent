"""Word files (.docx): the shared Docling path, plus fixes read from the Word file itself. Owner: Areeba.

    file -> convert() (Docling, cached) -> to_blocks() -> the DOCX rules below -> parsed_document()

Docling reads the text; python-docx reads the facts Docling misses (styles, fonts, hidden runs, content
controls), and docx_flowchart.py reads shapes and arrows. The rules run in this order:

 0. _drop_table_echoes the words of formatted table cells, which Docling repeats after the table, and a table
                       nested in a cell, which it repeats as a table of its own, are left out
 1. _drop_word_extras  the table of contents (a content control or a TOC field, with its "Contents" title) and
                       the cover page are left out
 2. _drop_hidden_text  text set to Hidden in Word is left out
 3. _mark_code         runs of monospace paragraphs become one code block, with Word's exact spacing
 4. _join_paragraphs   a paragraph Docling cut at a link, a bold word or an equation is one block again;
                       superscript and subscript are written out (O(n^2), H_2O)
 4b. _plain_formulas   Word's equations are written in the team's plain notation (latex_to_plain), the way PDF
                       formulas are; their LaTeX is kept in extra (see below)
 5. _mark_captions     Caption-style paragraphs become captions and take the id of the picture next to them
 6. _promote_titles    in a file without heading styles, bold title lines become headings
 7. _add_flowcharts    a flowchart drawn with shapes becomes one figure_text block listing its arrows

Word equations (OMML) arrive from Docling as exact LaTeX, so they need no Mathpix. They are written like a PDF
formula after Mathpix: a display equation is a formula block with text "(a + b)/2", extra["latex"] = Docling's
LaTeX and extra["formula_from"] = "omml"; an inline equation stays in its sentence ("costs O(n^2) in the worst
case"), and its paragraph gets extra["inline_latex"] = each equation's LaTeX in order, and the same formula_from.
An old equation (Equation Editor 3.0 or MathType, an embedded object) reaches Docling only as its preview picture.
docx_old_equations.py finds each one in the Word file and, when Mathpix is on (FORMULA_OCR=mathpix), reads its
picture; it then becomes a formula block like a PDF formula after Mathpix (formula_from = "mathpix"). One that is
not read leaves the file "degraded", with a message telling the teacher how to convert it.
Pictures add no text of their own (no OCR): to_blocks() keeps each one as a "[Figure]" block with its figure_id.
Stage times go into quality.seconds_taken (docx_*), next to the dispatcher's.
"""
import logging
import re
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import NamedTuple

from docx import Document as WordDocument
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml.ns import nsmap, qn
from docx.text.paragraph import Paragraph
from docling_core.types.doc import DoclingDocument, GroupItem, TableItem

from app.ingestion import messages
from app.ingestion.cleaning.common import clean_text, detect_lang, title_from_filename
from app.ingestion.contract import Block, ParsedDocument, ResourceMeta
from app.ingestion.converter import PARSER, PARSER_VERSION, convert
from app.ingestion.docling_blocks import to_blocks
from app.ingestion.documents import parsed_document
from app.ingestion.latex_notation import latex_to_plain
from app.ingestion.loaders.docx_flowchart import Flowchart, read_flowcharts
from app.ingestion.loaders.docx_old_equations import OldEquation, find_old_equations, read_old_equations
from app.ingestion.mathpix import formula_reader
from app.ingestion.registry import register
from app.ingestion.storage import Timer

logger = logging.getLogger("tta.ingestion")

_W = {"w": nsmap["w"]}
_TOC_STYLE = re.compile(r"toc (heading|\d)")                   # Word's names: "TOC Heading", "toc 1" ... "toc 9"
_SKIPPED_PARTS = {"Table of Contents", "Cover Pages"}          # Word content controls that are not course content
_FIELD_CHAR, _FIELD_CODE = qn("w:fldChar"), qn("w:instrText")
_TOC_TITLE_WORDS = 4                        # "Contents", "Table of Contents": the short line just before a TOC field
_P, _RUN, _HIDDEN = qn("w:p"), qn("w:r"), f'{qn("w:rPr")}/{qn("w:vanish")}'
_RUN_FONT, _RUN_STYLE = f'{qn("w:rPr")}/{qn("w:rFonts")}', f'{qn("w:rPr")}/{qn("w:rStyle")}'

_MONO_FONTS = {"consolas", "courier", "courier new", "lucida console", "lucida sans typewriter",
               "menlo", "monaco", "inconsolata", "andale mono"}
_MONO_WORDS = ("mono", "code")              # Cascadia Mono, Roboto Mono, Source Code Pro, Fira Code ...
_CODE_SHARE = 0.9                           # a paragraph is code when this share of its letters is monospace
_NOT_CODE_STYLE = re.compile(r"heading|title|caption|toc|list")
_RUN_SCRIPT = f'{qn("w:rPr")}/{qn("w:vertAlign")}'           # superscript / subscript
_SCRIPT_MARK = {"superscript": "^", "subscript": "_"}       # O(n^2), H_2O: how a raised or lowered run is written
_SCRIPT_SLACK = 3                           # letters: the raised/lowered text Docling may leave out, per gap
_OMATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath"    # a Word equation (OMML)
_ANCHOR_LOOKAHEAD = 200                     # blocks: how far ahead the paragraph an old equation goes after is looked for
_EQUATION = "\ue000"                        # where an equation sits in Word's written text: never in real text
_JOIN_LOOKAHEAD = 60                        # blocks: how far ahead a Word paragraph's pieces are looked for
_RUN_BOLD, _RUN_SIZE = f'{qn("w:rPr")}/{qn("w:b")}', f'{qn("w:rPr")}/{qn("w:sz")}'
_OUTLINE = f'{qn("w:pPr")}/{qn("w:outlineLvl")}'
_TITLE_WORDS = 12                          # a bold title line is short
_TITLE_LEVELS = 3                          # bold titles nest at most this deep, bigger font = higher level
_CAPTION_START = re.compile(r"(fig(ure)?|table|chart|graph|diagram)\b\.?\s*[\d:]", re.IGNORECASE)

# Flowcharts drawn with Word shapes: their arrows are read from the file (docx_flowchart.py).
_SHAPE_KINDS = ("paragraph", "heading", "list_item")   # the kinds Docling gives a shape's text
_SHAPE_GAP = 3                              # blocks: at most this many other blocks between two pieces of a chart


class _WordParagraph(NamedTuple):
    """One body paragraph as Word has it, for _join_paragraphs()."""
    letters: str                    # its letters and digits, lower case: equations have none in Word's run text
    written: str | None = None      # its text with ^ and _ and an _EQUATION mark per equation; None if it has neither
    leading: int = 0                # equations before its first words ("E = mc² links energy and mass")
    trailing: int = 0               # equations after its last words ("The mean is (a+b)/2.")


class _WordFacts(NamedTuple):
    """What Word knows about its paragraphs but Docling does not tell us."""
    captions: Counter[str]          # paragraphs in the Caption style
    skipped: Counter[str]           # table of contents and cover page lines
    visible: dict[str, str]         # text of a paragraph with hidden words -> the same text without them
    code: list[list[str]]           # runs of paragraphs set in a monospace font, line by line as Word shows them
    titles: list[tuple[str, int]]   # bold title lines (key, level), only for a file without any heading style
    paragraphs: list[_WordParagraph]   # each body paragraph: (its letters, its text written out with ^ and _
                                               # when it has superscript or subscript, else None)
    old_equations: tuple[OldEquation, ...] = ()     # Equation Editor 3.0 / MathType objects (docx_old_equations)
    pictures_expected: int = -1     # Docling pictures the body should give; -1 when that can't be worked out


def _norm(text: str) -> str:
    """Clean Word's text the same way to_blocks() cleans block text, so the two compare equal."""
    return " ".join(clean_text(text).split())


def _doc_parts(element) -> set[str]:
    """The kinds of Word content control around a paragraph, e.g. "Table of Contents" or "Cover Pages"."""
    return {
        kind
        for sdt in element.iterancestors(qn("w:sdt"))
        for kind in sdt.xpath("./w:sdtPr/w:docPartObj/w:docPartGallery/@w:val", namespaces=_W)
    }


def _is_hidden(run) -> bool:
    vanish = run.find(_HIDDEN)
    return vanish is not None and vanish.get(qn("w:val"), "true") not in ("0", "false")


def _own_runs(paragraph) -> list:
    """The paragraph's runs, also inside links and tracked insertions, but not those of a text box inside it."""
    return [run for run in paragraph.iter(_RUN) if next(run.iterancestors(_P)) is paragraph]


def _run_text(paragraph, keep_hidden: bool) -> str:
    """The paragraph's text, run by run. Deleted text is never included."""
    return "".join(run.text for run in _own_runs(paragraph) if keep_hidden or not _is_hidden(run))


def _runs_and_equations(paragraph) -> list:
    """The paragraph's own runs and equations in reading order. An equation's letters are not run text."""
    return [e for e in paragraph.iter(_RUN, _OMATH)
            if next(e.iterancestors(_P)) is paragraph and not any(True for _ in e.iterancestors(_OMATH))]


def _edge_equations(paragraph) -> tuple[int, int]:
    """How many equations come before the paragraph's first words and after its last ones:
    (1, 0) for "E = mc² links energy and mass", (0, 1) for "The mean is (a+b)/2." (a "." has no letters)."""
    kinds = [("eq" if e.tag == _OMATH else "word" if any(ch.isalnum() for ch in e.text) else "")
             for e in _runs_and_equations(paragraph) if e.tag == _OMATH or not _is_hidden(e)]
    kinds = [kind for kind in kinds if kind]
    if "word" not in kinds:
        return 0, 0                                 # equations only: a display equation, not joined
    first, last = kinds.index("word"), len(kinds) - 1 - kinds[::-1].index("word")
    return first, len(kinds) - 1 - last


def _script_text(paragraph) -> str | None:
    """The paragraph's text with its superscript and subscript written out (O(n^2), H_2O, 2^n) and an
    _EQUATION mark where each equation is (filled from its formula block later), or None when it has neither."""
    parts: list[str] = []
    found = False
    for run in _runs_and_equations(paragraph):
        if run.tag == _OMATH:
            parts.append(_EQUATION)                 # Word's runs carry the spaces around it
            found = True
            continue
        if _is_hidden(run):
            continue
        text = run.text
        align = run.find(_RUN_SCRIPT)
        mark = _SCRIPT_MARK.get(align.get(qn("w:val"), "")) if align is not None else None
        if mark and text.strip():
            found = True
            text = text.strip()
            text = f"{mark}{text}" if text.isalnum() else f"{mark}({text})"
        parts.append(text)
    return _norm("".join(parts)) if found else None


def _is_mono(font: str | None) -> bool:
    name = (font or "").casefold()
    return bool(name) and (name in _MONO_FONTS or any(word in name for word in _MONO_WORDS))


def _style_font(style) -> str | None:
    """A style's font, looking through the styles it is based on."""
    while style is not None:
        if style.font.name:
            return style.font.name
        style = style.base_style
    return None


def _run_font(run, paragraph_font: str | None, styles_by_id: dict) -> str | None:
    """The font a run is shown in: its own, else its character style's, else the paragraph style's.

    The document's default font is left out on purpose: it says nothing about the author marking code.
    """
    fonts = run.find(_RUN_FONT)
    if fonts is not None and (name := fonts.get(qn("w:ascii")) or fonts.get(qn("w:hAnsi"))):
        return name
    char_style = run.find(_RUN_STYLE)
    if char_style is not None and (name := _style_font(styles_by_id.get(char_style.get(qn("w:val"))))):
        return name
    return paragraph_font


def _key(text: str) -> str:
    """Words only: a title still matches when a loose ":" or "-" around it was cleaned away."""
    return " ".join(word for word in _norm(text).split() if any(ch.isalnum() for ch in word))


def _is_title_line(raw: str, letters: int, mono: int) -> bool:
    """Short, one line, not ending like a sentence, not a caption and not code."""
    text = " ".join(raw.split())
    return (bool(letters) and mono < _CODE_SHARE * letters and "\n" not in raw.strip()
            and 0 < len(text.split()) <= _TITLE_WORDS and not text.endswith((".", ",", ";"))
            and not _CAPTION_START.match(text))


def _style_value(style, read):
    """A style's own value, else the value of the style it is based on, and so on."""
    while style is not None:
        if (value := read(style)) is not None:
            return value
        style = style.base_style
    return None


def _bold_share_and_size(paragraph, style, styles_by_id: dict) -> tuple[float, float]:
    """The share of letters and digits that are bold, and the biggest font size (points), of the visible runs."""
    paragraph_bold = bool(_style_value(style, lambda s: s.font.bold))
    paragraph_size = _style_value(style, lambda s: s.font.size)
    bold_letters = all_letters = 0
    size = 0.0
    for run in _own_runs(paragraph):
        if _is_hidden(run):
            continue
        letters = sum(ch.isalnum() for ch in run.text)
        if not letters:
            continue
        flag = run.find(_RUN_BOLD)
        if flag is not None:
            bold = flag.get(qn("w:val"), "true") not in ("0", "false")
        else:
            char_style = run.find(_RUN_STYLE)
            char_bold = _style_value(styles_by_id.get(char_style.get(qn("w:val"))), lambda s: s.font.bold) \
                if char_style is not None else None
            bold = paragraph_bold if char_bold is None else char_bold
        all_letters += letters
        bold_letters += letters if bold else 0
        run_size = run.find(_RUN_SIZE)
        points = int(run_size.get(qn("w:val"))) / 2 if run_size is not None else (
            paragraph_size.pt if paragraph_size is not None else 0.0)
        size = max(size, points)
    return (bold_letters / all_letters if all_letters else 0.0), size


def _word_facts(path: Path) -> _WordFacts:
    empty = _WordFacts(captions=Counter(), skipped=Counter(), visible={}, code=[], titles=[], paragraphs=[])
    try:
        word = WordDocument(str(path))
    except Exception:
        logger.warning("Word styles not read, python-docx failed on %s", path.name, exc_info=True)
        return empty
    captions, skipped, visible = Counter(), Counter(), {}
    code: list[list[str]] = []
    lines: list[str] = []                   # the code run being collected
    heading_mono = heading_letters = 0      # to tell a file typed all in Courier from one with code in it
    has_headings = False
    title_lines: list[tuple[str, float]] = []    # (key, font size) of bold title lines
    styles_by_id = {style.style_id: style for style in word.styles}
    paragraphs: list[_WordParagraph] = []

    def end_code_run() -> None:
        while lines and not lines[-1].strip():
            lines.pop()                     # a code run never ends in blank lines
        if lines:
            code.append(list(lines))
        lines.clear()

    toc_field = set(_toc_field_paragraphs(word.element.body))   # kept in a set, so the same elements come back
    # body.iter() reaches every paragraph, also inside content controls and tables.
    # word.paragraphs returns only the top-level ones and misses the table of contents and cover page.
    for element in word.element.body.iter(_P, qn("w:tbl")):
        if element.tag != _P:
            end_code_run()                  # a table ends a code run
            continue
        text = _norm(_run_text(element, keep_hidden=True))
        style = Paragraph(element, word).style
        style_name = style.name.casefold() if style is not None else ""
        if text:
            if style_name == "caption":
                captions[text] += 1
            elif (_TOC_STYLE.fullmatch(style_name) or _doc_parts(element) & _SKIPPED_PARTS
                  or element in toc_field):
                skipped[text] += 1
            if any(_is_hidden(run) for run in _own_runs(element)):
                visible[text] = _norm(_run_text(element, keep_hidden=False))

        # Code and bold titles: only paragraphs in the body, not in a table cell or text box.
        # Code is a paragraph, not a heading, caption or list item, (nearly) all in a monospace font.
        if any(True for _ in element.iterancestors(qn("w:tc"), qn("w:txbxContent"))):
            continue
        if letters := _letters(_run_text(element, keep_hidden=False)):
            leading, trailing = _edge_equations(element)
            paragraphs.append(_WordParagraph(letters, _script_text(element), leading, trailing))
        raw = _run_text(element, keep_hidden=False)
        paragraph_font = _style_font(style)
        mono = total = 0
        for run in _own_runs(element):
            if _is_hidden(run):
                continue
            letters = len("".join(run.text.split()))
            total += letters
            if _is_mono(_run_font(run, paragraph_font, styles_by_id)):
                mono += letters
        if style_name.startswith(("heading", "title")):
            heading_mono, heading_letters = heading_mono + mono, heading_letters + total
        is_list = element.find(f'{qn("w:pPr")}/{qn("w:numPr")}') is not None
        if style_name.startswith(("heading", "title")) or element.find(_OUTLINE) is not None:
            has_headings = True
        elif not is_list and not _NOT_CODE_STYLE.search(style_name) and _is_title_line(raw, total, mono):
            bold, size = _bold_share_and_size(element, style, styles_by_id)
            if bold >= _CODE_SHARE:
                title_lines.append((_key(raw), size))
        if not raw.strip():
            if lines:
                lines.append("")            # a blank line inside a code run stays
            continue
        if (total and mono / total >= _CODE_SHARE and not is_list
                and not _NOT_CODE_STYLE.search(style_name)):
            lines.extend(raw.split("\n"))   # Shift+Enter inside a code paragraph starts a new line
        else:
            end_code_run()
    end_code_run()
    normal_font = _style_font(word.styles.default(WD_STYLE_TYPE.PARAGRAPH))
    if _is_mono(normal_font) or (heading_letters and heading_mono / heading_letters >= 0.5):
        code = []                           # the whole file is set in a monospace font: its look, not code
    titles: list[tuple[str, int]] = []
    if not has_headings:                    # a file with real headings keeps its bold lines as paragraphs
        sizes = sorted({size for _, size in title_lines}, reverse=True)
        titles = [(key, min(sizes.index(size) + 1, _TITLE_LEVELS)) for key, size in title_lines]
    old_equations, pictures = find_old_equations(word)
    return _WordFacts(captions=captions, skipped=skipped, visible=visible, code=code, titles=titles,
                      paragraphs=paragraphs, old_equations=tuple(old_equations), pictures_expected=pictures)


def _toc_field_paragraphs(body) -> list:
    """The paragraphs of a table of contents made as a Word field (a plain TOC field, not inside a content
    control, which _doc_parts() finds): its entries, from the field's start to its end, and the short title line
    just before it ("Contents"). A field never updated in Word has no entries, but its title is still found."""
    found: list = []
    depth = 0                               # open fields: the TOC field itself and the PAGEREF links inside it
    last_text = None                        # the last paragraph with words before the field
    for paragraph in body.iter(_P):
        if _doc_parts(paragraph) & _SKIPPED_PARTS:
            continue                        # a content control's table of contents: already left out
        words = _norm(_run_text(paragraph, keep_hidden=True))
        inside = depth > 0                  # the field started in an earlier paragraph: this is an entry
        for node in paragraph.iter(_FIELD_CHAR, _FIELD_CODE):
            if node.tag == _FIELD_CODE:
                if depth == 0 and (node.text or "").strip().upper().startswith("TOC"):
                    depth, inside = 1, True
                    if last_text is not None and _is_toc_title(last_text):
                        found.append(last_text)
            elif depth:
                kind = node.get(qn("w:fldCharType"))
                depth += 1 if kind == "begin" else -1 if kind == "end" else 0
        if words and inside:
            found.append(paragraph)
        elif words:
            last_text = paragraph
    return found


def _is_toc_title(paragraph) -> bool:
    """A short line that does not end like a sentence: "Contents", "Table of Contents"."""
    text = _norm(_run_text(paragraph, keep_hidden=True))
    return 0 < len(text.split()) <= _TOC_TITLE_WORDS and not text.endswith((".", ":", ";", ","))


def _drop_word_extras(blocks: list[Block], skipped: Counter[str]) -> list[Block]:
    """Leave out the table of contents and the cover page, and take their headings out of the heading paths.

    Each skipped line is used once. Both come before the real content, so a real heading with the same
    words is kept.
    """
    out: list[Block] = []
    dropped: list[list[str]] = []          # heading paths of dropped headings, each ending in its own text
    for block in blocks:
        key = _norm(block.text)
        if block.kind in ("heading", "paragraph") and skipped[key] > 0:
            skipped[key] -= 1
            if block.kind == "heading":
                dropped.append(block.heading_path)
            continue
        remove = {len(d) - 1 for d in dropped if block.heading_path[:len(d)] == d}
        if remove:
            path = [h for i, h in enumerate(block.heading_path) if i not in remove]
            block = block.model_copy(update={"heading_path": path})
        out.append(block)
    return out


def _drop_hidden_text(blocks: list[Block], visible: dict[str, str]) -> list[Block]:
    """Word's hidden text (Font > Hidden) is not shown to students, so it is not course content."""
    out: list[Block] = []
    for block in blocks:
        key = _norm(block.text)
        if block.kind in ("heading", "paragraph") and key in visible:
            if not visible[key]:
                continue                                    # the whole paragraph was hidden
            block = block.model_copy(update={"text": visible[key]})
        out.append(block)
    return out


def _words(text: str) -> list[str]:
    """The words of a code text, line by line as the cleaner sees them. Bare symbols ("}", "|") are skipped:
    the cleaner drops a line holding nothing else, so they cannot be matched reliably."""
    return [word for line in text.split("\n") for word in _norm(line).split()
            if any(ch.isalnum() for ch in word)]


def _code_span(blocks: list[Block], first: int, want: list[str]) -> int:
    """How many blocks from `first` hold exactly the words of a code run, in order; 0 if they don't."""
    got: list[str] = []
    for count, block in enumerate(blocks[first:], start=1):
        if block.kind not in ("paragraph", "code"):
            return 0
        got += _words(block.text)
        if got != want[:len(got)]:
            return 0
        if len(got) == len(want):
            return count
    return 0


def _mark_code(blocks: list[Block], code: list[list[str]]) -> list[Block]:
    """Make each run of monospace paragraphs one code block, with Word's exact spacing.

    Docling marks a monospace paragraph as code only when it looks like code ({ } = < >, a call, a def line),
    and not at all in a file without a Normal style, so commands like "ls -la" come back as paragraphs with
    their spacing cleaned away. A run may come back as a mix of paragraph and code blocks, and a line the
    cleaner empties ("}") has no block at all, so the text is taken from Word.
    """
    out = list(blocks)
    start = 0
    for lines in code:
        want = _words("\n".join(lines))
        if not want:
            continue
        for first in range(start, len(out)):
            span = _code_span(out, first, want)
            if span:
                text = "\n".join(line.rstrip() for line in lines).strip("\n")
                out[first:first + span] = [out[first].model_copy(update={"kind": "code", "text": text, "lang": "code"})]
                start = first + 1
                break
    return out


def _letters(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _completes(rest: list[Block], whole: str, end: int) -> bool:
    """Whether the next words (past any formula blocks) are the paragraph's last few letters: then a short
    last word like "is" is part of the paragraph, not a superscript the cleaner dropped."""
    if end >= len(whole):
        return False
    piece = next((_letters(block.text) for block in rest if block.kind != "formula"), "")
    return bool(piece) and whole.endswith(piece) and whole.find(piece, end) >= end


def _paragraph_span(blocks: list[Block], first: int, whole: str, slack: int, leading: int = 0,
                    trailing: int = 0) -> int:
    """How many blocks from `first` make up the Word paragraph whose letters are `whole`; 0 if they don't.

    An equation inside the sentence comes as a formula block between two pieces (its letters are not in Word's
    run text). `slack` letters may be missing between pieces: a superscript "2" the cleaner dropped.
    A paragraph that starts with `leading` equations starts with that many formula blocks, and one that ends
    with `trailing` equations ends with that many. Word says so, so a display equation on its own line is
    never pulled into the paragraph before or after it.
    """
    lead = blocks[first:first + leading]
    if len(lead) < leading or any(block.kind != "formula" for block in lead):
        return 0
    end = 0
    for count, block in enumerate(blocks[first + leading:], start=1):
        if block.kind == "formula" and count > 1:
            continue
        piece = _letters(block.text)
        allowed = ("paragraph", "list_item") if count > 1 or leading else ("paragraph", "list_item", "heading",
                                                                             "caption")
        if block.kind not in allowed or not piece:       # a heading or caption is matched only whole, to keep step
            return 0
        at = (0 if whole.startswith(piece) else -1) if count == 1 else whole.find(piece, end)
        if at < 0 or at - end > slack:
            return 0
        end = at + len(piece)
        if len(whole) - end <= slack and not _completes(blocks[first + leading + count:], whole, end):
            tail = blocks[first + leading + count:first + leading + count + trailing]
            if len(tail) < trailing or any(block.kind != "formula" for block in tail):
                return 0
            return leading + count + trailing
    return 0


def _plain(latex: str) -> str:
    """An equation in the team's plain notation; Docling's LaTeX as it is if it can't be written so."""
    try:
        return latex_to_plain(latex) or latex
    except Exception:                       # latex_to_plain never sees a broken formula in the tests; never crash
        logger.debug("equation kept as LaTeX: %r", latex, exc_info=True)
        return latex


def _joined(pieces: list[Block]) -> str:
    """The pieces' own text as one sentence: an equation in plain notation, no space before . , ; : ) or after (."""
    out = ""
    for block in pieces:
        text = _plain(block.text) if block.kind == "formula" else block.text
        if out and text[0] not in ".,;:!?)]}" and out[-1] not in "([{":
            out += " "
        out += text
    return out


def _with_equations(written: str, pieces: list[Block]) -> str:
    """Word's text with ^ and _, each equation put back where Word has it (in plain notation, like _joined).

    When Word's equations and the formula blocks don't pair up one to one, the pieces are joined instead:
    a superscript may then stay unmarked, but no equation is ever lost.
    """
    formulas = [block.text for block in pieces if block.kind == "formula"]
    if written.count(_EQUATION) != len(formulas):
        return _joined(pieces)
    for latex in formulas:
        written = written.replace(_EQUATION, _plain(latex), 1)
    return " ".join(written.split())


def _join_paragraphs(blocks: list[Block], paragraphs: list[_WordParagraph]) -> list[Block]:
    """Make each Word paragraph that Docling cut into pieces one block again.

    Docling starts a new piece wherever the formatting changes inside a sentence: a link, a bold label
    ("Funding:" + "None."), an inline equation, a superscript. Each piece became its own block, and a piece
    that is only "2" or "." was dropped by the cleaner, so "O(n2)" read "O(n" + ") time". Word's paragraphs
    are matched to the blocks in order by their letters; the pieces are joined with their own text (links
    and equations keep Docling's form), and a paragraph with superscript or subscript takes Word's text,
    written with ^ and _, with its equations put back in, and so does a paragraph with an equation (a "." after
    the last equation is a piece the cleaner dropped). A paragraph may start or end with an equation.
    A paragraph that is already one block is left as it is.
    """
    out = list(blocks)
    start = 0
    for whole, written, leading, trailing in paragraphs:
        for first in range(start, min(start + _JOIN_LOOKAHEAD, len(out))):
            span = _paragraph_span(out, first, whole, _SCRIPT_SLACK if written else 0, leading, trailing)
            if not span:
                continue
            base = out[first + leading]                     # the first words: the joined block keeps their kind
            pieces = out[first:first + span]
            if base.kind in ("paragraph", "list_item") and (span > 1 or (written and written != base.text)):
                text = _with_equations(written, pieces) if written else _joined(pieces)
                extra = dict(base.extra)
                if latex := [block.text for block in pieces if block.kind == "formula"]:
                    extra.update(inline_latex=latex, formula_from="omml")
                out[first:first + span] = [base.model_copy(update={"text": text, "extra": extra})]
            start = first + 1
            break
    return out


def _plain_formulas(blocks: list[Block]) -> list[Block]:
    """Each formula block left (a display equation) in plain notation, its LaTeX kept: the PDF formula form."""
    return [block.model_copy(update={"text": _plain(block.text),
                                     "extra": {**block.extra, "latex": block.text, "formula_from": "omml"}})
            if block.kind == "formula" and "latex" not in block.extra else block for block in blocks]


def _anchor(blocks: list[Block], start: int, letters: str) -> int | None:
    """The block an old equation goes after: the first from `start` holding the paragraph's letters; -1 for an
    equation before any words (it goes first); None if the paragraph is not found."""
    if not letters:
        return -1
    for n in range(start, min(start + _ANCHOR_LOOKAHEAD, len(blocks))):
        if blocks[n].kind not in ("formula", "figure") and letters in _letters(blocks[n].text):
            return n
    return None


def _add_old_equations(blocks: list[Block], equations: tuple[OldEquation, ...], latex: list[str | None],
                       pictures_sure: bool) -> tuple[list[Block], int]:
    """Each old equation read becomes a formula block, written like a PDF formula after Mathpix: plain notation,
    extra["latex"], extra["formula_from"] = "mathpix". An inline one goes right after its sentence (not inside it:
    Docling's text has no mark where it stood), one on its own line after the paragraph before it. Its Docling
    picture, a "[Figure]" with no words (or nothing, when the picture was icon-sized), is taken out when the count
    of pictures agrees. Returns the blocks and how many equations are still missing."""
    out, drop = list(blocks), set()
    missing, cursor, last_at, run = 0, 0, None, 0
    for equation, tex in zip(equations, latex):
        at = _anchor(out, cursor, equation.after) if tex is not None and equation.after is not None else None
        if at is None:
            missing += 1
            continue
        run = run + 1 if at == last_at else 1                    # several after one paragraph keep their order
        near = out[max(at, 0)] if out else None
        if near is None:
            missing += 1
            continue
        out.insert(at + run, Block(seq=0, kind="formula", text=_plain(tex), heading_path=near.heading_path,
                                   loc=near.loc, lang=near.lang, extra={"latex": tex, "formula_from": "mathpix"}))
        last_at, cursor = at, max(at, 0)
        if pictures_sure and equation.picture is not None:
            drop.add(f"#/pictures/{equation.picture}")
    return [b for b in out if not (b.kind == "figure" and b.extra.get("ref") in drop)], missing


def _docling_images(doc: DoclingDocument) -> dict[int, object]:
    """Docling's picture N -> its image (PIL), for the pictures it could draw."""
    images = {}
    for n, picture in enumerate(doc.pictures):
        try:
            if picture.image is not None and (image := picture.image.pil_image) is not None:
                images[n] = image
        except Exception:                       # a picture Docling stored badly: just not used
            continue
    return images


def _table_cell_refs(doc: DoclingDocument) -> set[str]:
    """Ids of what Docling keeps under a table and is already in the table's text: the formatted words of a cell,
    and a table nested in a cell (its words are in the outer table's cell)."""
    refs: set[str] = set()
    for item in [*doc.texts, *doc.tables]:
        node = item
        while node.parent is not None:
            node = node.parent.resolve(doc)
            if isinstance(node, TableItem):
                refs.add(item.self_ref)
                break
    return refs


def _drop_table_echoes(blocks: list[Block], cell_refs: set[str]) -> list[Block]:
    """Docling keeps a formatted cell (bold "S1H1") both in the table and as a text under it, so the cell's
    words came out again as paragraphs after the table. A table nested in a cell came out a second time as a
    table of its own. The outer table block already holds both."""
    return [b for b in blocks if b.kind == "figure" or b.extra.get("ref") not in cell_refs]


def _mark_captions(blocks: list[Block], captions: Counter[str]) -> list[Block]:
    out: list[Block] = []
    for block in blocks:
        key = _norm(block.text)
        if block.kind == "paragraph" and captions[key] > 0:
            captions[key] -= 1
            block = block.model_copy(update={"kind": "caption"})
        out.append(block)
    return _link_captions(out)


def _link_captions(blocks: list[Block]) -> list[Block]:
    """Tie each caption to the picture next to it (contract 2.1).

    Word keeps a caption ("Figure 2: ...") as a paragraph of its own and Docling does not tie it to the
    picture, so the picture comes as a "[Figure]" placeholder with no words. A caption right below the
    placeholder (or else right above it) takes its figure_id, and the placeholder goes: the caption now
    shows that a figure was there. A table's caption is left alone.
    """
    out = list(blocks)
    taken: set[int] = set()
    for i, block in enumerate(out):
        if block.kind != "caption" or block.figure_id or block.text.casefold().startswith("table"):
            continue
        for j in (i - 1, i + 1):
            if 0 <= j < len(out) and j not in taken and out[j].kind == "figure":
                out[i] = block.model_copy(update={"figure_id": out[j].figure_id})
                taken.add(j)
                break
    return [block for k, block in enumerate(out) if k not in taken]


def _promote_titles(blocks: list[Block], titles: list[tuple[str, int]], title: str) -> list[Block]:
    """In a file without any heading style, its bold title lines are its headings: make them headings and
    give every block the heading path above it, so each section gets its own chunks.

    Without this, the chunker packs paragraphs by size alone and a title can end up at the bottom of the
    previous section's chunk, away from the text it names. A title with the same words as the file's title
    is already heading_path[0], so it adds no level.
    """
    if not titles or any(block.kind == "heading" for block in blocks):
        return blocks                       # Docling found real headings (e.g. a style in another language)
    levels: dict[str, deque[int]] = defaultdict(deque)
    for key, level in titles:
        levels[key].append(level)
    stack: list[tuple[int, str]] = []
    out: list[Block] = []
    for block in blocks:
        key = _key(block.text)
        if block.kind == "paragraph" and levels.get(key):
            level = levels[key].popleft()
            if block.text.casefold().split() != title.casefold().split():
                stack = [h for h in stack if h[0] < level] + [(level, block.text)]
            out.append(block.model_copy(update={"kind": "heading", "heading_path": [title] + [h[1] for h in stack]}))
        elif stack:
            out.append(block.model_copy(update={"heading_path": block.heading_path[:1] + [h[1] for h in stack]}))
        else:
            out.append(block)
    return out


def _plain_words(text: str) -> str:
    """Letters and digits only, lower case, space around: "Records removed before screening:" contains the
    piece "before screening" that Docling split off where the bold ends."""
    return " " + " ".join(re.findall(r"\w+", _norm(text).casefold())) + " "


def _shape_text_refs(doc: DoclingDocument) -> set[str]:
    """Ids of the texts Docling took from Word text boxes, i.e. the words inside shapes."""
    refs: set[str] = set()
    for item in doc.texts:
        node = item
        while node.parent is not None:
            node = node.parent.resolve(doc)
            if isinstance(node, GroupItem) and node.name == "textbox":
                refs.add(item.self_ref)
                break
    return refs


def _flowcharts(path: Path) -> list[Flowchart]:
    try:
        return read_flowcharts(path)
    except Exception:                       # a drawing this reader does not understand must not stop the file
        logger.warning("flowcharts not read in %s", path.name, exc_info=True)
        return []


def _add_flowcharts(blocks: list[Block], charts: list[Flowchart],
                    shape_refs: set[str]) -> tuple[list[Block], set[str]]:
    """Put each flowchart, written out with its arrows, where Docling left the loose words of its shapes.

    Docling gives each paragraph inside a shape as its own block ("Records screened", "(n =3007)", ...) and
    nothing about the arrows. A block is a piece of a flowchart when it came from a shape and its words are
    in one of the flowchart's paragraphs (Docling may split a paragraph where the formatting changes).
    The longest run of such blocks, with at most _SHAPE_GAP other blocks between two of them, is replaced
    by one figure_text block in the place of the first one. A shape's text elsewhere in the file is kept.
    Returns the blocks and the ids of the blocks taken out.
    """
    out = list(blocks)
    taken: set[str] = set()
    for chart in charts:
        paragraphs = [words for text in chart.texts if (words := _plain_words(text)).strip()]
        hits = [i for i, block in enumerate(out)
                if block.kind in _SHAPE_KINDS and block.extra.get("ref") in shape_refs
                and (words := _plain_words(block.text)).strip() and any(words in p for p in paragraphs)]
        if not hits:
            logger.info("a flowchart was read but Docling has no text from its shapes; left as it was")
            continue
        runs = [[hits[0]]]
        for i in hits[1:]:
            if i - runs[-1][-1] <= _SHAPE_GAP + 1:
                runs[-1].append(i)
            else:
                runs.append([i])
        run = max(runs, key=len)
        first = out[run[0]]
        chart_block = Block(
            seq=0, kind="figure_text", text=chart.text, heading_path=first.heading_path, loc=first.loc,
            lang=detect_lang(chart.text), extra={"ref": first.extra.get("ref"), "source": "shapes"},
        )
        taken.update(out[i].extra.get("ref") for i in run)
        drop = set(run)
        out = out[:run[0]] + [chart_block] + [b for i, b in enumerate(out) if i > run[0] and i not in drop]
    return out, taken


@register("docx", heavy=True)
def load(path: Path, meta: ResourceMeta) -> ParsedDocument:
    timer = Timer()
    title = title_from_filename(meta.file_name)
    with timer("docx_convert"):                 # Docling, or its cached result
        conversion = convert(path, "docx", meta.file_sha256)
    with timer("docx_word_facts"):              # styles, fonts, hidden runs, read with python-docx
        facts = _word_facts(path)
    with timer("docx_blocks"):
        blocks = to_blocks(conversion.document, "docx", title)
        blocks = _drop_table_echoes(blocks, _table_cell_refs(conversion.document))
        blocks = _drop_word_extras(blocks, facts.skipped)
        blocks = _drop_hidden_text(blocks, facts.visible)
        blocks = _mark_code(blocks, facts.code)
        blocks = _join_paragraphs(blocks, facts.paragraphs)
        blocks = _plain_formulas(blocks)
        blocks = _mark_captions(blocks, facts.captions)
        blocks = _promote_titles(blocks, facts.titles, title)
    missing = 0
    if facts.old_equations:
        with timer("docx_old_equations"):       # Mathpix, when FORMULA_OCR=mathpix; answers are cached
            sure = facts.pictures_expected == len(conversion.document.pictures)
            latex = read_old_equations(list(facts.old_equations),
                                       _docling_images(conversion.document) if sure else {}, formula_reader())
            blocks, missing = _add_old_equations(blocks, facts.old_equations, latex, sure)
    with timer("docx_flowcharts"):
        charts = _flowcharts(path)
        if charts:
            blocks, _ = _add_flowcharts(blocks, charts, _shape_text_refs(conversion.document))
    problems = [*conversion.problems]
    if missing:                                 # their content is missing, so the status drops to "degraded"
        problems.append(messages.old_equations(missing))
    doc = parsed_document(
        meta, title=title, blocks=blocks, parser=PARSER, parser_version=PARSER_VERSION,
        units_total=len(blocks), problems=problems,
    )
    doc.quality.seconds_taken.update(timer.seconds)
    return doc
