"""restore_code_lines(): PDF code listings get their line breaks and indentation back.

Docling finds code listings (label `code`) but builds their text like a paragraph's: it strips every line and joins
the lines with single spaces, so

    struct Node {
        int value;

comes back as "struct Node { int value;". The PDF itself still says where every character sits. This module reads
the characters inside each listing's box from the PDF text layer and puts each one back on its line (by its height
on the page) and in its column (by its distance from the listing's left edge).

It never changes what Docling says is in a listing, only how it is laid out: the rebuilt text must have Docling's
words in Docling's order, or Docling's text is kept. Two things make that check pass on real books:
- where the box is: Docling measures from the corner of the visible page, pdfium from the PDF's own origin. They
  are the same point in most PDFs, but one of our books has its pages start at (54, 55), so both are tried.
- Docling's boxes can overlap: a piece of a line inside this box that Docling gave to another item is left out.
- Docling's box can miss part of its own item: when it merges two overlapping regions it keeps one region's box.
  Then the whole page is searched, and the pieces closest to the box are taken.
- a word broken at the end of a line ("type-" / "compatible") is one word to Docling: its halves are joined.
- the chapter tab on the page's edge is no part of any listing, but Docling's box can reach it: its characters
  are left out of the page (pdf_furniture finds them).

Docling's code box often holds sentences too ("Here's the output:", "is better than"). Books print code in a
fixed-width font, where every letter is equally wide, and sentences in an ordinary one; the PDF names each
character's font, and the letters' widths tell which fonts are fixed-width. So a line of the listing in an ordinary
font leaves it as a paragraph of its own, in its place. A line that starts in the code font and ends in a note
("c1=0    <- counts are initially 0") stays code. Nothing is split unless the listing has characters in a font
known to be fixed-width: some books print code in an ordinary font, and a font with few letters cannot be told.

The other way round, Docling's paragraphs hold code too (a whole listing with its output, book page 164), and it
takes some code for list items ("1: 22") or formulas ("day1 = 5;"). When most of the book's listings are in a
fixed-width font, whole lines in that font become code, in their place; a listing made only of sentences becomes
a paragraph. A paragraph changes only when the PDF has exactly Docling's words in its box.
"""
import ctypes
import logging
import math
import re
import statistics
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c
from docling_core.types.doc import BoundingBox, CoordOrigin, DocItem, DocItemLabel, DoclingDocument

from app.ingestion.cleaning.common import clean_text, detect_lang
from app.ingestion.contract import Block
from app.ingestion.pdf_furniture import tab_characters

logger = logging.getLogger(__name__)

_MARGIN = 2.0          # points: a character belongs to a box when its centre is inside the box plus this margin
_MAX_EMPTY_LINES = 2   # a bigger gap is where Docling's box skipped another item's lines, not real empty lines
_PIECE_GAP = 1.5       # columns: a gap this wide (two spaces or more) splits a line into pieces
_WORD_GAP = 0.3        # columns: a gap this wide is a space between two words
_FONT_PAGES = 60       # pages sampled, spread over the file, to tell the fixed-width fonts from the others
_FONT_LETTERS = 40     # letters a font needs on those pages before it is called either
_SAME_WIDTH = 0.15     # points: two letters this close in width are equally wide
_OVERLAP = 2.0         # points: boxes of blocks one after the other that overlap more than this, top to bottom
_RUN_BLOCKS = 20       # at most this many blocks, one after the other on a page, are laid out again together
_PARAGRAPH_GAP = 1.4   # line distances: a gap this much wider than the usual one between two lines starts a paragraph
_SENTENCE_SHARE = 0.2  # a line with this share of its letters in an ordinary font is a sentence, not code
# Docling turns these into plain ASCII in all text; we do the same so both versions can be compared word by word.
# In code they are wrong anyway: a student who copies “hello” into a compiler gets an error.
_ASCII = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "⁄": "/", "\x02": "-",
                        "—": "-", "–": "-",                # long dashes: "a—b—c" in a code comment
                        "•": "·"})                         # a bullet Docling reads as "·" (Google Slides' Calibri)
_LIGATURES = range(0xFB00, 0xFB07)                      # ﬀ ﬁ ﬂ ﬃ ﬄ ﬅ ﬆ
_PRIVATE = range(0xE000, 0xF900)    # a font's own drawing pieces (the OOP book's long arrows): no character at all


@dataclass(frozen=True)
class _Char:
    text: str
    left: float        # where the character starts, in points
    right: float       # where the next character would start
    y: float           # vertical centre: every character on one line shares it
    height: float
    fixed: bool | None = None   # its font is fixed-width (True), ordinary (False), or not known (None)
    spaced: bool = False        # the PDF has a space just before it: a new word begins here
    font: str = ""              # the font's name, as the PDF gives it


@dataclass(frozen=True)
class _Page:
    height: float
    corner: tuple[float, float]     # bottom-left corner of the visible page (the crop box), in PDF points
    chars: list[_Char]


def restore_code_lines(blocks: Sequence[Block], doc: DoclingDocument, path: Path) -> list[Block]:
    """The same blocks, with each code block's text rebuilt from the PDF, the sentences inside a listing taken out
    as paragraphs, and the code-font lines inside Docling's paragraphs, list items and formulas made code.
    Rebuilt code blocks get extra["lines_from"] = "pdf_text", blocks made from another kind extra["split_from"] =
    that kind, so a check script can count them; all keep Docling's id in extra["ref"]."""
    items = {item.self_ref: item for item in doc.texts}
    if not any(b.kind == "code" and _label(items, b) == DocItemLabel.CODE for b in blocks):
        return list(blocks)                              # Docling found no code at all: don't even open the PDF
    pages: dict[int, _Page | None] = {}                  # each page's characters, read once
    counts: Counter = Counter()
    pdf = pdfium.PdfDocument(str(path))
    try:
        fonts = _font_kinds(pdf)
        listings = {n: _found(items[b.extra["ref"]], b.text, pdf, pages, fonts)
                    for n, b in enumerate(blocks) if b.kind == "code" and _label(items, b) == DocItemLabel.CODE}
        listed = [c for chars in listings.values() if chars for c in chars]
        code_font = sum(c.fixed is True for c in listed) > sum(c.fixed is False for c in listed)
        merged = _merged_runs(blocks, items, pdf, pages, fonts, counts) if code_font else {}
        out: list[Block] = []
        skip_to = -1
        for n, block in enumerate(blocks):
            if n <= skip_to:
                continue
            if n in merged:
                skip_to, new = merged[n]
            elif n in listings:
                new = _listing_blocks(block, listings[n], code_font, counts)
            elif code_font and block.kind in _TEXT_KINDS and block.extra.get("ref") in items:
                new = _text_blocks(block, items[block.extra["ref"]], pdf, pages, fonts, counts)
            else:
                new = [block]
            out += new
    finally:
        pdf.close()
    empty = sum(not b.text for b in out)
    if empty:                                            # the contract refuses an empty text: the whole file would fail
        logger.warning("code listings: %d pieces with no text left were dropped", empty)
        out = [b for b in out if b.text]
    logger.info("code listings: %d rebuilt from the PDF text layer, %d with sentences taken out, %d of only "
                "sentences; %d paragraphs, list items or formulas with code-font lines; %d regions Docling cut into "
                "overlapping items", counts["rebuilt"], counts["split"], counts["sentences"], counts["text"],
                counts["merged"])
    return [b if b.seq == n else b.model_copy(update={"seq": n}) for n, b in enumerate(out)]


_TEXT_KINDS = {"paragraph", "list_item", "formula"}     # Docling's text blocks that can hold code-font lines


def _label(items: dict[str, DocItem], block: Block) -> DocItemLabel | None:
    item = items.get(block.extra.get("ref"))
    return item.label if item is not None else None


def _listing_blocks(block: Block, found: list[_Char] | None, code_font: bool, counts: Counter) -> list[Block]:
    """A code block: rebuilt from the PDF, split where it holds sentences, or a paragraph when it holds only
    sentences in a book that prints its code in a fixed-width font (book page 237: "17. Here's a function:")."""
    if found is None:
        logger.debug("kept Docling's text for %s: the PDF does not have its words there", block.extra["ref"])
        return [block]
    parts = _parts(found)
    lines, width = _lines(found), _width(found)
    # a word broken at the end of a line: Docling joined its halves with the hyphen, or without it
    hyphen = "-" if Counter(_joined_words(lines, width, "-")) == Counter(_ascii(block.text).split()) else ""
    if code_font and (all(c.fixed is False for c in found) or [kind for kind, _ in parts] == ["sentence"]):
        counts["sentences"] += 1
        return [_part_block(block, "sentence", found, found, hyphen)]
    if len(parts) == 1:                                  # the usual case: the whole box is code
        text = _ascii(_layout(found))
        if text == block.text:
            return [block]
        counts["rebuilt"] += 1
        return [block.model_copy(update={"text": text, "extra": {**block.extra, "lines_from": "pdf_text"}})]
    counts["rebuilt"] += 1
    counts["split"] += 1
    return [_part_block(block, kind, chars, found, hyphen) for kind, chars in parts]


def _merged_runs(blocks: Sequence[Block], items: dict[str, DocItem], pdf: pdfium.PdfDocument,
                 pages: dict[int, _Page | None], fonts: dict[str, bool],
                 counts: Counter) -> dict[int, tuple[int, list[Block]]]:
    """{first block: (last block, the blocks that replace them)} for each run of blocks, one after the other on a
    page, whose boxes overlap, in a region with code-font lines. Docling sometimes cuts one region into overlapping
    items: the end of a long line in a second code item (book page 189), a listing's separator line in the paragraph
    below it (page 205), two listings and their sentences interleaved (page 216), a line of code cut in two
    (page 174), a paragraph whose box swallowed the one before it (page 195), an item of leftover words whose box
    covers the five items before it (page 352). The region is then laid out again from the PDF, line by line, top
    to bottom."""
    places = [_place(block, items, pdf, pages, fonts) for block in blocks]
    runs: dict[int, tuple[int, list[Block]]] = {}
    n = 0
    while n < len(blocks):
        for end, region in _runs_from(places, n):
            run = blocks[n:end + 1]
            new = _merged(run, [items[b.extra["ref"]] for b in run], pages[places[n][0]], region)
            if new is not None:
                runs[n] = (end, new)
                counts["merged"] += 1
                n = end
                break
        n += 1
    return runs


def _runs_from(places: list[tuple[int, BoundingBox] | None], n: int) -> list[tuple[int, BoundingBox]]:
    """The runs that start at block n, as (last block, region), the biggest first. One: the longest run of blocks
    on n's page whose boxes are all joined to each other through overlaps, in whatever order Docling put them (book
    page 352: only the last item overlaps the ones before it). Two: each next block overlaps the region so far."""
    if places[n] is None:
        return []
    page = places[n][0]
    last = n
    while last + 1 < len(places) and last + 1 - n < _RUN_BLOCKS and places[last + 1] is not None \
            and places[last + 1][0] == page:
        last += 1
    runs = []
    for end in range(last, n, -1):                       # the longest joined run
        boxes = [places[k][1] for k in range(n, end + 1)]
        if _joined(boxes):
            runs.append((end, _union(boxes)))
            break
    end, region = n, places[n][1]                        # each next block overlapping the region so far
    while end < last and _overlap(region, places[end + 1][1]) > _OVERLAP:
        end, region = end + 1, _union([region, places[end + 1][1]])
    if end > n and (not runs or runs[0][0] != end):
        runs.append((end, region))
    return runs


def _overlap(a: BoundingBox, b: BoundingBox) -> float:
    """How far two boxes measured from the page's bottom overlap top to bottom, in points (negative: a gap)."""
    return min(a.t, b.t) - max(a.b, b.b)


def _joined(boxes: list[BoundingBox]) -> bool:
    """Every box is joined to every other through boxes that overlap top to bottom."""
    joined, rest = [boxes[0]], boxes[1:]
    while rest:
        near = [box for box in rest if any(_overlap(box, other) > _OVERLAP for other in joined)]
        if not near:
            return False
        joined += near
        rest = [box for box in rest if box not in near]
    return True


def _union(boxes: list[BoundingBox]) -> BoundingBox:
    return BoundingBox(l=min(b.l for b in boxes), r=max(b.r for b in boxes), t=max(b.t for b in boxes),
                       b=min(b.b for b in boxes), coord_origin=CoordOrigin.BOTTOMLEFT)


def _place(block: Block, items: dict[str, DocItem], pdf: pdfium.PdfDocument, pages: dict[int, _Page | None],
           fonts: dict[str, bool]) -> tuple[int, BoundingBox] | None:
    """(page, Docling's box measured from the page's bottom) of a code or text block with one box, or None."""
    item = items.get(block.extra.get("ref"))
    if (block.kind != "code" and block.kind not in _TEXT_KINDS) or item is None or len(item.prov) != 1:
        return None
    page = _page(pdf, pages, item.prov[0].page_no, fonts)
    return (item.prov[0].page_no, item.prov[0].bbox.to_bottom_left_origin(page.height)) if page else None


def _merged(run: Sequence[Block], run_items: list[DocItem], page: _Page, region: BoundingBox) -> list[Block] | None:
    """The run's region from the PDF as code and paragraphs, top to bottom; None unless the PDF has exactly the
    run's words in the region (in any order: that is what Docling mixed up). A wider gap between two lines of
    sentences starts a new paragraph."""
    wanted = Counter(_ascii(w) for item in run_items for w in (getattr(item, "text", "") or
                                                                getattr(item, "orig", "") or "").split())
    for box in _boxes(region, page):
        chars = [c for c in page.chars if _inside(c, box)]
        if not any(c.fixed for c in chars):              # not here: try the box measured from the page's corner
            continue
        lines, width = _lines(chars), _width(chars)
        hyphen = next((h for h in ("", "-") if Counter(_joined_words(lines, width, h)) == wanted), None)
        if hyphen is None:
            continue
        refs = [b.extra["ref"] for b in run]
        left = min(c.left for c in chars if c.fixed)
        kinds = [_line_kind(line, width) for line in lines]
        if "code" not in kinds:                          # overlapping paragraphs with no code: not ours to redo
            return None
        gaps = [above[0].y - below[0].y for above, below in zip(lines, lines[1:])]
        usual = statistics.median(gaps) if gaps else math.inf    # the distance from one line to the next
        numbered = _numbered_lines(lines, width)        # book page 944: answers "17. a, c", "18. ..."
        out: list[tuple[str, bool, list[list[_Char]]]] = []         # (kind, starts a numbered item, lines)
        for n, (kind, line) in enumerate(zip(kinds, lines)):
            item = kind == "sentence" and n in numbered          # code is never cut: a menu "1. Add" is output
            wide = kind == "sentence" and n and gaps[n - 1] > _PARAGRAPH_GAP * usual
            if n and kinds[n - 1] == kind and not wide and not item:
                out[-1][2].append(line)
            else:
                out.append((kind, item, [line]))
        blocks = []
        for kind, item, part in out:
            extra = {**run[0].extra, "merged_from": refs}
            if kind == "code":
                text = _ascii(_layout([c for line in part for c in line], left))
                blocks.append(run[0].model_copy(update={"kind": "code", "text": text, "lang": "code",
                                                        "extra": {**extra, "lines_from": "pdf_text"}}))
            else:
                text = clean_text(" ".join(_joined_words(part, width, hyphen)))
                blocks.append(run[0].model_copy(update={"kind": "list_item" if item else "paragraph", "text": text,
                                                        "lang": detect_lang(text), "extra": extra}))
        return blocks
    return None


def _joined_words(lines: list[list[_Char]], width: float, hyphen: str) -> list[str]:
    """The lines' words; a word broken at the end of a line (pdfium marks the break with U+FFFE) joined again."""
    words: list[str] = []
    broken = False
    for line in lines:
        for n, word in enumerate(_words(line, width)):
            if broken and n == 0:
                words[-1] += word
            else:
                words.append(word)
            broken = False
        if words and words[-1].endswith("\ufffe"):
            words[-1] = words[-1][:-1] + hyphen
            broken = True
    return words


def _text_blocks(block: Block, item: DocItem, pdf: pdfium.PdfDocument, pages: dict[int, _Page | None],
                 fonts: dict[str, bool], counts: Counter) -> list[Block]:
    """A paragraph, list item or formula with whole lines in the code font: those lines become code, in their
    place (book page 164: the PARTINIT listing and its output came out as one paragraph); the sentences keep
    Docling's words and their kind. A formula changes only when it is all code ("day1 = 5;"). A numbered list that
    Docling read as one item ("1. d (half credit for b) 2. definition 3. void foo() ...", book page 950) becomes
    one list item per number. Docling's words must be exactly the PDF's words in the box, or nothing changes; a
    numbered list item's number counts as one of its words, as the PDF prints it."""
    if len(item.prov) != 1:
        return [block]
    prov = item.prov[0]
    page = _page(pdf, pages, prov.page_no, fonts)
    raw = (getattr(item, "text", "") or getattr(item, "orig", "") or "").split()   # a formula's words: orig
    if page is None or not raw or not all(_ascii(word) for word in raw):
        return [block]
    marker = getattr(item, "marker", "") if getattr(item, "enumerated", False) else ""
    choices = ([[marker] + raw] if marker and raw[0] != marker else []) + [raw]
    for box in _boxes(prov.bbox, page):
        chars = [c for c in page.chars if _inside(c, box)]
        if not any(c.fixed for c in chars) and not any(c.text.isdigit() for c in chars):
            continue                                     # no code and no numbered list: nothing to do (quick)
        lines, width = _lines(chars), _width(chars)
        for words_of_item in choices:
            words = _line_words(lines, width, [_ascii(word) for word in words_of_item])
            if words is not None:
                break
        else:
            continue
        kinds = ["code" if _code_font_line(line) else "sentence" for line in lines]
        numbered = _numbered_lines(lines, width) if block.kind in ("paragraph", "list_item") else []
        numbered = numbered if numbered[:1] == [0] else []     # a list item or paragraph that starts the list
        if ("code" not in kinds and not numbered) or (block.kind == "formula" and "sentence" in kinds):
            return [block]
        counts["text"] += 1
        return _text_parts(block, lines, kinds, words, words_of_item, numbered)
    return [block]


def _numbered_lines(lines: list[list[_Char]], width: float) -> list[int]:
    """The lines that start the items of a numbered list: the first line that starts with a number "k." and each
    later one that starts with the next number, "k+1.", "k+2." and so on. Empty unless there are two or more."""
    starts, expected = [], None
    for n, line in enumerate(lines):
        words = _words(line, width)
        if not words:
            continue
        if expected is None:
            number = re.fullmatch(r"(\d{1,3})\.", words[0])
            if number is not None:
                starts, expected = [n], int(number.group(1)) + 1
        elif words[0] == f"{expected}.":
            starts.append(n)
            expected += 1
    return starts if len(starts) > 1 else []


def _code_font_line(line: list[_Char]) -> bool:
    fixed = sum(c.fixed is True for c in line)
    return fixed > 0 and fixed >= 0.9 * (fixed + sum(c.fixed is False for c in line))


def _line_words(lines: list[list[_Char]], width: float, wanted: list[str]) -> list[int] | None:
    """How many of Docling's words each line holds, or None when the lines' words are not Docling's words. A word
    broken at the end of a line (pdfium marks the break with U+FFFE) counts on the line where it starts; Docling
    joins its halves, with or without the hyphen."""
    pieces = [(word, n) for n, line in enumerate(lines) for word in _words(line, width)]
    counts = [0] * len(lines)
    k = i = 0
    while i < len(pieces) and k < len(wanted):
        word, n = pieces[i]
        if word.endswith("\ufffe") and i + 1 < len(pieces) and \
                wanted[k] in (word[:-1] + pieces[i + 1][0], word[:-1] + "-" + pieces[i + 1][0]):
            i += 2                                       # the two halves of a broken word
        elif wanted[k] in (word, word.replace("\ufffe", "-")):
            i += 1
        else:
            return None
        counts[n] += 1
        k += 1
    return counts if i == len(pieces) and k == len(wanted) else None


def _text_parts(block: Block, lines: list[list[_Char]], kinds: list[str], words: list[int], raw: list[str],
                numbered: list[int]) -> list[Block]:
    """The block cut where its lines change from code to sentences and back, and where a numbered list's next item
    starts. Code is laid out from the PDF; sentences keep Docling's words. The items of a numbered list are list
    items; other sentences keep the block's kind."""
    code = [c for line, kind in zip(lines, kinds) if kind == "code" for c in line]
    left = min((c.left for c in code), default=0.0)
    runs: list[tuple[str, list[int]]] = []
    for n, kind in enumerate(kinds):
        if runs and runs[-1][0] == kind and not (kind == "sentence" and n in numbered):
            runs[-1][1].append(n)
        else:
            runs.append((kind, [n]))
    lead = "- " if block.kind == "list_item" and block.text.startswith("- ") else ""   # an unnumbered item's mark
    out, first = [], 0
    for kind, numbers in runs:
        count = sum(words[n] for n in numbers)
        extra = {**block.extra, "split_from": block.kind}
        if kind == "code":
            text = _ascii(_layout([c for n in numbers for c in lines[n]], left))
            out.append(block.model_copy(update={"kind": "code", "text": text, "lang": "code",
                                                "extra": {**extra, "lines_from": "pdf_text"}}))
        elif count:
            text = (lead if first == 0 else "") + clean_text(" ".join(raw[first:first + count]))
            out.append(block.model_copy(update={"kind": "list_item" if numbered else block.kind, "text": text,
                                                "lang": detect_lang(text), "extra": extra}))
        first += count
    return out


def _page(pdf: pdfium.PdfDocument, pages: dict[int, _Page | None], page_no: int,
          fonts: dict[str, bool] | None) -> _Page | None:
    if page_no not in pages:
        pages[page_no] = _read_page(pdf, page_no, fonts) if 1 <= page_no <= len(pdf) else None
    return pages[page_no]


def _found(item: DocItem, docling_text: str, pdf: pdfium.PdfDocument, pages: dict[int, _Page | None],
           fonts: dict[str, bool] | None = None) -> list[_Char] | None:
    """The PDF's characters of Docling's listing, or None when the PDF does not have Docling's words in its box."""
    if len(item.prov) != 1:                              # Docling gives a code item one box, on one page
        return None
    prov = item.prov[0]
    page = _page(pdf, pages, prov.page_no, fonts)
    if page is None:
        return None
    wanted = _ascii(docling_text).split()
    if not wanted:
        return None
    boxes = _boxes(prov.bbox, page)
    for box in boxes:                                    # the usual case: all of Docling's words are in its box
        for pieces in _joined_pieces(_pieces([c for c in page.chars if _inside(c, box)])):
            found = _matching(pieces, wanted)
            if found:
                return found[1]
    for everywhere in _joined_pieces(_pieces(page.chars)):   # the box missed part of the item: the whole page
        choices = [_matching(everywhere, wanted, [_distance(piece, box) for piece, _ in everywhere])
                   for box in boxes]
        best = min((choice for choice in choices if choice), default=None, key=lambda choice: choice[0])
        if best:
            return best[1]
    return None


def _joined_pieces(pieces: list[tuple[list[_Char], list[str]]]) -> list[list[tuple[list[_Char], list[str]]]]:
    """The pieces as they are, or, when a word is broken at the end of a line (pdfium marks the break with U+FFFE),
    with its halves joined into one piece, once without the hyphen and once with it: Docling joins them one way or
    the other ("typecompatible", book page 532). Then both lines belong to one item or neither does."""
    if not any(words and words[-1].endswith("\ufffe") for _, words in pieces):
        return [pieces]
    choices = []
    for hyphen in ("", "-"):
        out: list[tuple[list[_Char], list[str]]] = []
        for piece, words in pieces:
            if out and out[-1][1] and out[-1][1][-1].endswith("\ufffe") and words and \
                    abs(piece[0].y - out[-1][0][-1].y) > piece[0].height / 2:      # the first piece of the next line
                before, after = out[-1]
                out[-1] = (before + piece, after[:-1] + [after[-1][:-1] + hyphen + words[0]] + words[1:])
            else:
                out.append((piece, words))
        choices.append(out)
    return choices


def _rebuild(item: DocItem, docling_text: str, pdf: pdfium.PdfDocument, pages: dict[int, _Page | None]) -> str:
    """The listing laid out from the PDF, or "" when the PDF does not have Docling's words in its box."""
    found = _found(item, docling_text, pdf, pages)
    return _ascii(_layout(found)) if found else ""


def _font_kinds(pdf: pdfium.PdfDocument) -> dict[str, bool]:
    """{font name: True if it is fixed-width} for the fonts with enough letters on pages spread over the file.
    In a fixed-width font every letter of a line is equally wide; in an ordinary one "i" and "m" are not. Either of
    two measures shows it: the letters' boxes, or the steps from one letter's start to the next one's. A slanted
    code font has boxes of uneven width but even steps: PF1.pdf prints its comments in NimbusMonL-BoldObli, whose
    boxes vary (about two thirds the usual width) while every step is 5.98 points, and its 941 comment lines were
    taken for sentences and cut out of 360 listings."""
    same, letters, even, steps = Counter(), Counter(), Counter(), Counter()
    x, y = ctypes.c_double(), ctypes.c_double()
    count = len(pdf)
    for index in sorted({n * count // _FONT_PAGES for n in range(min(count, _FONT_PAGES))}):
        page = pdf[index]
        textpage = page.get_textpage()
        try:
            runs: dict[tuple[str, int], list[float]] = defaultdict(list)     # (font, line) -> letter widths
            gaps: dict[tuple[str, int], list[float]] = defaultdict(list)     # (font, baseline) -> steps
            before = None                        # (font, baseline) and start of the letter just before, if a letter
            for i in range(textpage.count_chars()):
                if not textpage.get_text_range(i, 1).isalpha():
                    before = None
                    continue
                font = _font_name(textpage, i)
                left, bottom, right, top = textpage.get_charbox(i, loose=True)
                runs[(font, round((bottom + top) / 2))].append(right - left)
                pdfium_c.FPDFText_GetCharOrigin(textpage.raw, i, ctypes.byref(x), ctypes.byref(y))
                key = (font, round(y.value))
                if before is not None and before[0] == key:
                    gaps[key].append(x.value - before[1])
                before = (key, x.value)
        finally:
            textpage.close()
            page.close()
        for (font, _), widths in runs.items():
            same[font] += _alike(widths)
            letters[font] += len(widths)
        for (font, _), between in gaps.items():
            even[font] += _alike(between)
            steps[font] += len(between)
    return {font: same[font] >= 0.9 * n or (steps[font] >= _FONT_LETTERS and even[font] >= 0.9 * steps[font])
            for font, n in letters.items() if n >= _FONT_LETTERS}


def _alike(values: Sequence[float]) -> int:
    """How many of the values are as wide as the most common one."""
    usual = Counter(round(v, 1) for v in values).most_common(1)[0][0]
    return sum(abs(v - usual) <= _SAME_WIDTH for v in values)


def _font_name(textpage: pdfium.PdfTextPage, index: int) -> str:
    name = ctypes.create_string_buffer(128)
    flags = ctypes.c_int()
    if not pdfium_c.FPDFText_GetFontInfo(textpage.raw, index, name, len(name), ctypes.byref(flags)):
        return ""
    return name.value.decode("latin-1")


def _read_page(pdf: pdfium.PdfDocument, page_no: int, fonts: dict[str, bool] | None = None) -> _Page:
    page = pdf[page_no - 1]
    textpage = page.get_textpage()
    try:
        chars = []
        spaced = False
        tab = tab_characters(page, textpage)
        for i in range(textpage.count_chars()):
            if i in tab:                                 # the chapter tab on the page's edge is no item's text
                spaced = True
                continue
            text = textpage.get_text_range(i, 1)
            if not text or text.isspace():               # spaces are rebuilt from the positions, but they mark words:
                spaced = True                            # letter boxes can reach into the gap ("of type", pdfium 156)
                continue
            # "loose" box: the character's full slot, so in a monospace font every box is exactly one column wide
            left, bottom, right, top = textpage.get_charbox(i, loose=True)
            font = _font_name(textpage, i)
            fixed = fonts.get(font) if fonts else None
            chars.append(_Char(text, left, right, (bottom + top) / 2, top - bottom, fixed, spaced, font))
            spaced = False
        left, bottom, _, _ = page.get_cropbox()
        return _Page(page.get_height(), (left, bottom), chars)
    finally:
        textpage.close()
        page.close()


def _parts(chars: list[_Char]) -> list[tuple[str, list[_Char]]]:
    """The listing as ("code", characters), ("sentence", characters) and ("item", characters) parts, top to bottom:
    each line in an ordinary font is a sentence, and a sentence that starts with the next number of a numbered list
    starts an item of it (book page 944: Docling made one listing of the answers 16 to 28 and their code). Only a
    listing with characters in a font known to be fixed-width is split."""
    if not any(c.fixed for c in chars):                  # no character in a font known to be fixed-width
        return [("code", chars)]
    lines, width = _lines(chars), _width(chars)
    kinds = [_line_kind(line, width) for line in lines]
    if "sentence" not in kinds:
        return [("code", chars)]
    numbered = _numbered_lines(lines, width)
    parts: list[tuple[str, list[_Char]]] = []
    for n, (kind, line) in enumerate(zip(kinds, lines)):
        if kind == "sentence" and n in numbered:
            parts.append(("item", list(line)))
        elif parts and (parts[-1][0] == kind or (kind == "sentence" and parts[-1][0] == "item")):
            parts[-1][1].extend(line)
        else:
            parts.append((kind, list(line)))
    return parts


def _line_kind(line: list[_Char], width: float) -> str:
    """ "code" or "sentence". A line whose first piece, before a gap, is in the code font is code: program output
    with a note beside it ("total = 42.5  <- the sum so far"). Otherwise a line is a
    sentence when a fifth or more of its letters and digits are in an ordinary font: a sentence can be full of code
    words ("calls update() and draw() again and again. The run() method"),
    while a line of code has none in an ordinary font, or only an answer's number ("13. cout << setw(10);"). A
    listing's line number does not count: a bare number at the start of the line, in an ordinary font
    (DataStructures.pdf pages 36 and 38: "16 }" was a sentence, and an empty line, only its number "2", one with no
    text at all); an answer's "16." keeps its period and counts. A line of unknown fonts stays code."""
    first_word = _words(line, width)[:1]                 # a listing's line number: "16" in the text font
    skip = len(first_word[0]) if first_word and first_word[0].isdigit() and \
        all(c.fixed is False for c in line[:len(first_word[0])]) else 0
    letters = [c for c in line[skip:] if c.text.isalnum()]
    fixed = sum(c.fixed is True for c in letters)
    ordinary = sum(c.fixed is False for c in letters)
    first = 1                                            # characters in the line's first piece
    while first < len(line) and line[first].left - line[first - 1].right <= width * _PIECE_GAP:
        first += 1
    head = line[:first]                                  # the note's arrow has no known font: it does not count
    if fixed + ordinary == 0 or (first < len(line) and any(c.fixed for c in head)
                                 and all(c.fixed is not False for c in head)):
        return "code"
    return "sentence" if ordinary >= _SENTENCE_SHARE * (fixed + ordinary) else "code"


def _part_block(block: Block, kind: str, chars: list[_Char], listing: list[_Char], hyphen: str = "") -> Block:
    """One part of a listing: code laid out in its columns, or a sentence or a numbered list's item as text."""
    if kind == "code":                                   # columns counted from the listing's own left edge
        left = min((c.left for c in listing if c.fixed is not False), default=min(c.left for c in listing))
        text = _ascii(_layout(chars, left))
        return block.model_copy(update={"text": text, "extra": {**block.extra, "lines_from": "pdf_text"}})
    text = clean_text(" ".join(_joined_words(_lines(chars), _width(listing), hyphen)))
    return block.model_copy(update={"kind": "list_item" if kind == "item" else "paragraph", "text": text,
                                    "lang": detect_lang(text), "extra": {**block.extra, "split_from": "code"}})


def _boxes(bbox: BoundingBox, page: _Page) -> list[BoundingBox]:
    """Where Docling's box can be in pdfium's coordinates: as given (Docling's pypdfium2 reader), or measured from
    the visible page's corner (Docling's default reader, docling-parse). One box when the corner is (0, 0)."""
    box = bbox.to_bottom_left_origin(page.height)
    dx, dy = page.corner
    if (dx, dy) == (0, 0):
        return [box]
    return [box, BoundingBox(l=box.l + dx, r=box.r + dx, t=box.t + dy, b=box.b + dy,
                             coord_origin=CoordOrigin.BOTTOMLEFT)]


def _inside(c: _Char, box: BoundingBox) -> bool:
    x = (c.left + c.right) / 2
    return box.l - _MARGIN <= x <= box.r + _MARGIN and box.b - _MARGIN <= c.y <= box.t + _MARGIN


def _distance(piece: list[_Char], box: BoundingBox) -> float:
    """How far a piece of a line is from the box, in points: 0 when it is inside."""
    left, right, y = piece[0].left, piece[-1].right, piece[0].y
    across = max(0.0, box.l - right, left - box.r)
    down = max(0.0, box.b - y, y - box.t)
    return across + down


def _pieces(chars: list[_Char]) -> list[tuple[list[_Char], list[str]]]:
    """The characters as pieces of lines, each with its words. A piece ends at a gap of two spaces or more.
    Docling builds its items from whole text cells, which end at such gaps, so a piece is in a listing entirely or
    not at all."""
    if not chars:
        return []
    width = _width(chars)
    pieces: list[list[_Char]] = []
    for line in _lines(chars):
        pieces.append([line[0]])
        for previous, c in zip(line, line[1:]):
            if c.left - previous.right > width * _PIECE_GAP:
                pieces.append([c])
            else:
                pieces[-1].append(c)
    return [(piece, _words(piece, width)) for piece in pieces]


def _words(piece: list[_Char], width: float) -> list[str]:
    words = [piece[0].text]
    for previous, c in zip(piece, piece[1:]):
        if c.spaced or c.left - previous.right > width * _WORD_GAP:
            words.append(c.text)
        else:
            words[-1] += c.text
    return [word for word in map(_ascii, words) if word]          # a word of a font's drawing pieces is no word


def _matching(pieces: list[tuple[list[_Char], list[str]]], wanted: list[str],
              distances: list[float] | None = None) -> tuple[float, list[_Char]] | None:
    """The pieces whose words, one piece after another, are exactly Docling's words, as (cost, their characters);
    None if no choice of pieces gives them. Pieces that Docling gave to another item are left out. When several
    choices give the words (the same line can appear twice on a page), the cost decides: the sum of the chosen
    pieces' distances from Docling's box. Without distances every choice costs 0 and the earliest one is taken.

    Dynamic programming: cost[i][j] is the cheapest way for pieces i, i+1, ... to give exactly wanted[j:]
    (infinite: impossible). It is filled from the end, then read from the start, following the cheapest choice."""
    n, m = len(pieces), len(wanted)
    distances = distances or [0.0] * n
    cost = [[math.inf] * (m + 1) for _ in range(n + 1)]
    take = [[False] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        cost[i][m] = 0.0                                     # nothing left to find: done, for free
    for i in range(n - 1, -1, -1):
        words = pieces[i][1]
        for j in range(m - 1, -1, -1):
            leave = cost[i + 1][j]                           # leave piece i to another item
            took = distances[i] + cost[i + 1][j + len(words)] if wanted[j:j + len(words)] == words else math.inf
            take[i][j] = took <= leave and took < math.inf   # on a tie, take: the earliest choice wins
            cost[i][j] = min(took, leave)
    if cost[0][0] == math.inf:
        return None
    chosen, j = [], 0
    for i, (piece, words) in enumerate(pieces):
        if j < m and take[i][j]:
            chosen += piece
            j += len(words)
    return cost[0][0], chosen


def _layout(chars: list[_Char], left: float | None = None) -> str:
    """Characters back into lines (by height on the page) and columns (by distance from the left edge)."""
    if not chars:
        return ""
    width = _width(chars)                                                 # one column
    left = min(c.left for c in chars) if left is None else left           # column 0
    lines = _lines(chars)
    gaps = [above[0].y - below[0].y for above, below in zip(lines, lines[1:])]
    # the usual distance between two lines; never more than 1.5 character heights, or two lines with an empty
    # line between them would look like normal spacing
    pitch = min(statistics.median(gaps), 1.5 * statistics.median(c.height for c in chars)) if gaps else 0.0
    out: list[str] = []
    for n, line in enumerate(lines):
        if n and pitch:
            empty = round(gaps[n - 1] / pitch) - 1                        # a double distance was an empty line
            out += [""] * max(0, min(empty, _MAX_EMPTY_LINES))
        out.append(_line_text(line, left, width))
    return "\n".join(out).replace("\ufffe", "-")         # pdfium's mark of a line ending in a hyphen


def _width(chars: list[_Char]) -> float:
    return statistics.median(c.right - c.left for c in chars) or 1.0


def _lines(chars: list[_Char]) -> list[list[_Char]]:
    lines: list[list[_Char]] = []
    for c in sorted(chars, key=lambda c: -c.y):                           # top of the page first
        if lines and abs(lines[-1][0].y - c.y) <= c.height / 2:
            lines[-1].append(c)
        else:
            lines.append([c])
    return [sorted(line, key=lambda c: c.left) for line in lines]         # left to right


def _line_text(line: list[_Char], left: float, width: float) -> str:
    """One line. In code (a monospace font: every letter equally wide) each word starts in its column, so
    indentation and lined-up comments come back. A sentence that Docling put in the listing (Times-Roman: letters
    of different widths) has no columns: its words get single spaces. Inside a word the letters simply follow each
    other, or a wide letter would push the next one into another column and look like a space ("An d"). Each piece
    of such a line still starts in its column: program output with a note beside it keeps the gap before the note
    ("n=0        <- starts at zero")."""
    widths = [c.right - c.left for c in line]
    if max(widths) - min(widths) > 0.1 * width:
        pieces = [[line[0]]]
        for previous, c in zip(line, line[1:]):
            if c.left - previous.right > width * _PIECE_GAP:
                pieces.append([c])
            else:
                pieces[-1].append(c)
        text = ""
        for piece in pieces:
            column = max(0, round((piece[0].left - left) / width))
            text += " " * max(1 if text else 0, column - len(text)) + " ".join(_words(piece, width))
        return text
    text, previous = "", None
    for c in line:
        if previous is not None and not c.spaced and c.left - previous.right <= width * _WORD_GAP:
            text += c.text                                                # the same word
            previous = c
            continue
        column = round((c.left - left) / width)
        if column > len(text):
            text += " " * (column - len(text))                            # indentation, or spaces inside the line
        elif previous is not None and not text.endswith(" "):
            text += " "                                                   # a narrow font: at least one space
        text += c.text
        previous = c
    return text


def _ascii(text: str) -> str:
    text = text.translate(_ASCII)
    return "".join(unicodedata.normalize("NFKC", ch) if ord(ch) in _LIGATURES else ch
                   for ch in text if ord(ch) not in _PRIVATE)
