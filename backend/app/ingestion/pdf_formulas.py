"""read_formulas(): display formulas with stacked parts get read by a formula reader (Mathpix) from a picture.

The PDF's text layer has a formula's characters but not their places: "S = 1 1 - A" is S = 1/(1 - A), and
"N∑ i=0 2 i" is ∑_(i=0)^N 2^i. mark_scripts() puts back what it can measure (small raised and lowered characters),
not stacked parts. Experiment 1b (PDF testing log): on DataStructures.pdf's display formulas the local fix got the
ones without stacked parts, and Mathpix got all 15 right. So, for each display formula (Docling's formula label, or
a block it called code that has no sign of code, like the sum on page 313):

1. only formulas with stacked or smaller parts are sent. A formula whose characters all stand on one line, at one
   size ("S - AS = 1", "A = d, y, n, a, m, i, c"), is already right in the text layer; Mathpix even joined the
   numbers of "6 5 2 3 + 8 ∗" into 6523. Its characters, read from the PDF inside Docling's box, tell which is which.
2. the formula is cut out of the page (300 dpi) and the picture is read. Every answer is kept under the picture's
   hash (data/ingestion/_cache/formulas), so the same formula is never paid for twice. A formula Docling cut into
   blocks whose boxes share characters is cut out and read as one, into the first block (extra["merged_from"] names
   the pieces); if that answer does not match, each piece is read on its own.
3. the answer must have the PDF's letters and digits, each as many times: a reader can invent ("5 - AS = 1" for
   "S - AS = 1", CodeFormulaV2 in Experiment 1b), the PDF's characters cannot. They are read twice: by pdfium,
   inside Docling's box, and by Docling, whose reading can be wrong (PF1.pdf pages 96 and 205: a Greek letter from a
   symbol font comes out as the Latin letter at its place, "2pr" for 2πr, which pdfium reads right); the answer
   must match one of them. The one difference allowed is the equation's number at the end ("(7.6)"), which Mathpix
   leaves out: it is written back after the answer (52 of DataStructures.pdf's 181 answers). A character the PDF
   does not name (a math font's Ω, read by pdfium as UNNAMED) stands for any one letter. An answer that fails
   keeps the block's text as mark_scripts() left it; the log names any command the converter did not know.
4. the block's text becomes the formula in plain notation (latex_to_plain: "∑_(i=0)^N 2^i = 2^(N+1) - 1"); the LaTeX
   is kept in extra["latex"] and extra["formula_from"] names the reader.

Formulas that could not be read keep the PDF's text, and the teacher gets a note (nothing is missing, so the status
stays ok). A picture the reader says holds no single formula (a sentence Docling called code) keeps its text too,
without a note. With no reader (FORMULA_OCR off, the default), nothing changes.
"""
import hashlib
import io
import json
import logging
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

import pypdfium2 as pdfium
from docling_core.types.doc import DoclingDocument

from app.ingestion import messages
from app.ingestion.contract import Block
from app.ingestion.latex_notation import latex_to_plain
from app.ingestion.mathpix import FormulaReadError, NotAFormula, ReaderUnavailable
from app.ingestion.pdf_math import UNNAMED, code_label_wrong, page_glyphs
from app.ingestion.storage import data_dir, note_stage, write_text_atomic

logger = logging.getLogger(__name__)

_DPI = 300              # a formula's smallest scripts stay sharp
_MARGIN = 3.0           # points around Docling's box, so the cut never clips a character
_INSIDE = 1.5           # points: a character belongs to the box when its middle is this close to it
_SMALLER = 0.9          # a character at most this share of the formula's biggest size is a script
_STACKED = 0.3          # sizes: characters over each other whose baselines differ by more are stacked
_OVERLAP = 0.5          # share of the narrower character's width two characters must share to be over each other
_BIG = set("∑∏∫∮√∐⋃⋂")
_CACHE_VERSION = "1"    # change it when what is sent changes (dpi, margin), so old answers are not reused
_NUMBER = re.compile(r"\((\d+(?:\.\d+)*)\)\s*$")     # an equation's number at the end of its line: (7.6)


class Reader(Protocol):
    name: str

    def read(self, png: bytes) -> str: ...


def read_formulas(blocks: Sequence[Block], doc: DoclingDocument, path: Path,
                  reader: Reader | None) -> tuple[list[Block], list[str]]:
    """The blocks, with display formulas read where the reader could; and the notes for the teacher."""
    out = list(blocks)
    wanted = [n for n, b in enumerate(out) if b.loc.page and (b.kind == "formula" or code_label_wrong(b))]
    if reader is None or not wanted:
        note_stage(reader=reader.name if reader else "off", display_formulas=len(wanted))
        return out, []
    places = _places(doc)
    counts, start, stopped, api_seconds = Counter(), time.monotonic(), False, 0.0
    dropped: set[int] = set()                  # pieces joined into the block before them
    pdf = pdfium.PdfDocument(str(path))
    try:
        glyphs: dict[int, list] = {}
        pieces: dict[int, tuple[int, list, tuple]] = {}      # block -> (page, its characters, its box for the cut)
        for n in wanted:
            place = places.get(out[n].extra.get("ref", ""))
            if place is None or not 1 <= place[0] <= len(pdf):
                counts["no place"] += 1
                continue
            page_no, box = place
            if page_no not in glyphs:
                glyphs[page_no] = [g for g in page_glyphs(pdf, page_no) if g.text != " "]
            page = pdf[page_no - 1]
            try:
                pieces[n] = (page_no, *_inside(page, box, glyphs[page_no]))
            finally:
                page.close()

        def attempt(unit: list[int]) -> tuple[bool, Counter]:
            """Read the blocks of `unit` as one formula: (written, what to count)."""
            nonlocal stopped, api_seconds
            tally: Counter = Counter()
            page_no = pieces[unit[0]][0]
            order = {id(g): k for k, g in enumerate(glyphs[page_no])}
            inside = sorted({id(g): g for n in unit for g in pieces[n][1]}.values(), key=lambda g: order[id(g)])
            if not _structured(inside):
                tally["plain"] += 1
                return False, tally
            tally["structured"] += 1
            if stopped:                        # the reader is unavailable: counted, not cut or sent
                tally["not read"] += 1
                return False, tally
            page = pdf[page_no - 1]
            try:
                png = _cut(page, _union([pieces[n][2] for n in unit]))
            finally:
                page.close()
            asked, cached = time.monotonic(), False
            try:
                latex, cached = read_cached(reader, png)
            except ReaderUnavailable as error:
                logger.warning("formula reader stopped: %s", error)
                tally["not read"] += 1
                stopped = True
                return False, tally
            except NotAFormula as error:
                logger.info("formula on page %d is no formula: %s", page_no, error)
                tally["no formula"] += 1
                return False, tally
            except FormulaReadError as error:
                logger.info("formula on page %d not read: %s", page_no, error)
                tally["not read"] += 1
                return False, tally
            finally:
                if not cached:                 # the reader was asked: an API call, whatever came back
                    counts["api calls"] += 1
                    api_seconds += time.monotonic() - asked
            tally["from cache"] += cached
            unknown: set[str] = set()
            plain = latex_to_plain(latex, unknown)
            docling = "\n".join(out[n].text for n in unit)
            text = _settled(plain, ["".join(g.text for g in inside), docling])
            if text is None:
                logger.info("formula on page %d: the answer's characters differ from the PDF's, kept: %r -> %r%s",
                            page_no, docling, plain,
                            f" (LaTeX the converter does not know: {', '.join(sorted(unknown))})" if unknown else "")
                tally["not read"] += 1
                return False, tally
            tally["read"] += 1
            first = out[unit[0]]
            extra = {**first.extra, "latex": latex, "formula_from": reader.name}
            if len(unit) > 1:
                extra["merged_from"] = [out[n].extra.get("ref") for n in unit]
                tally["joined"] += len(unit) - 1
                dropped.update(unit[1:])
            out[unit[0]] = first.model_copy(update={"text": text, "extra": extra})
            return True, tally

        for unit in _units(pieces):
            written, tally = attempt(unit)
            if written or len(unit) == 1:
                counts.update(tally)
                continue
            for n in unit:                     # read as one, the pieces did not match: each is tried on its own
                counts.update(attempt([n])[1])
    finally:
        pdf.close()
    if dropped:
        out = [b for n, b in enumerate(out) if n not in dropped]
        out = [b if b.seq == n else b.model_copy(update={"seq": n}) for n, b in enumerate(out)]
    logger.info("formulas: %d display formulas, %d plain, %d with stacked parts (%d answers kept from before), "
                "%d read, %d not read, %d no formula, %d without a place, %d pieces joined, in %.1f s", len(wanted),
                counts["plain"], counts["structured"], counts["from cache"], counts["read"], counts["not read"],
                counts["no formula"], counts["no place"], counts["joined"], time.monotonic() - start)
    note_stage(reader=reader.name, display_formulas=len(wanted), plain=counts["plain"],
               structured=counts["structured"], api_calls=counts["api calls"], api_seconds=round(api_seconds, 3),
               answers_from_cache=counts["from cache"], read=counts["read"], not_read=counts["not read"],
               no_formula=counts["no formula"], no_place=counts["no place"], pieces_joined=counts["joined"])
    formulas = counts["structured"] - counts["no formula"]
    notes = [messages.formulas_not_read(counts["not read"], formulas)] if counts["not read"] else []
    return out, notes


def _places(doc: DoclingDocument) -> dict[str, tuple[int, tuple[float, float, float, float]]]:
    """Docling id -> (page, box measured from the page's bottom-left corner: left, bottom, right, top)."""
    places = {}
    for item, _ in doc.iterate_items(with_groups=False):
        prov = getattr(item, "prov", None) or []
        if len(prov) != 1 or prov[0].page_no not in doc.pages:
            continue
        box = prov[0].bbox.to_bottom_left_origin(doc.pages[prov[0].page_no].size.height)
        places[item.self_ref] = (prov[0].page_no, (box.l, box.b, box.r, box.t))
    return places


def _inside(page: pdfium.PdfPage, box: tuple[float, float, float, float], glyphs: list) -> tuple[list, tuple]:
    """The characters in Docling's box, and the box measured from the visible page's corner (for the cut).

    Docling measures from the visible page's corner (its default PDF reader) or from the PDF's own origin (its
    pypdfium2 reader); they differ when a page does not start at (0, 0) (one of our books starts at (54, 55)). pdfium
    gives the characters from the PDF's origin. The reading that puts more characters in the box is the right one."""
    left, bottom, _, _ = page.get_cropbox()
    readings = [((box[0] + left, box[1] + bottom, box[2] + left, box[3] + bottom), box),       # from the corner
                (box, (box[0] - left, box[1] - bottom, box[2] - left, box[3] - bottom))]       # from the origin
    best = max(readings, key=lambda r: len(_within(glyphs, r[0])))       # max() keeps the first on a tie
    return _within(glyphs, best[0]), best[1]


def _units(pieces: dict[int, tuple[int, list, tuple]]) -> list[list[int]]:
    """The formula blocks to read, one by one, except a formula Docling cut into pieces: blocks one after the other
    on the same page whose boxes share characters are read as one (DataStructures.pdf page 327: "T(N/4) N/4 =
    T(N/8)" and "N/8 +1 ... T(2) 2 = T(1) 1 +1", the second box reaching up into the first's denominators; page 422:
    "LCv = min" and "(v,w)∈E (LCw - cv,w)"). Read apart, each picture holds a piece of the other, and the shared
    characters came out in both blocks."""
    units: list[list[int]] = []
    for n in sorted(pieces):
        before = units[-1][-1] if units else None
        if before == n - 1 and pieces[before][0] == pieces[n][0] and \
                {id(g) for g in pieces[before][1]} & {id(g) for g in pieces[n][1]}:
            units[-1].append(n)
        else:
            units.append([n])
    return units


def _union(boxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _within(glyphs: list, box: tuple[float, float, float, float]) -> list:
    l, b, r, t = box
    return [g for g in glyphs if l - _INSIDE <= (g.left + g.right) / 2 <= r + _INSIDE
            and b - _INSIDE <= g.base + g.size * 0.3 <= t + _INSIDE]


def _structured(glyphs: list) -> bool:
    """Stacked parts, smaller characters, a big operator, a Greek letter or a character the font does not name."""
    if not glyphs:
        return False
    size = max(g.size for g in glyphs)
    for g in glyphs:
        greek = "GREEK" in unicodedata.name(g.text[0], "")
        if g.text in _BIG or g.text == UNNAMED or greek or g.size < _SMALLER * size:
            return True
    for n, a in enumerate(glyphs):
        for b in glyphs[n + 1:]:
            shared = min(a.right, b.right) - max(a.left, b.left)
            narrower = min(a.right - a.left, b.right - b.left)
            if narrower > 0 and shared > _OVERLAP * narrower and abs(a.base - b.base) > _STACKED * size:
                return True
    return False


def _cut(page: pdfium.PdfPage, box: tuple[float, float, float, float]) -> bytes:
    """The box (from the visible page's bottom-left corner) cut out of the page as a PNG."""
    width, height = page.get_size()
    l, b, r, t = box
    crop = (max(0.0, l - _MARGIN), max(0.0, b - _MARGIN), max(0.0, width - r - _MARGIN), max(0.0, height - t - _MARGIN))
    out = io.BytesIO()
    page.render(scale=_DPI / 72, crop=crop).to_pil().save(out, format="PNG")
    return out.getvalue()


def read_cached(reader: Reader, png: bytes) -> tuple[str, bool]:
    """(LaTeX, whether it came from the cache). Answers are kept whatever the check says: asking again costs the
    same and gets the same answer. Failures are not kept, so the next run tries again. Public: the DOCX loader's
    old equations use the same cache, so each picture is paid for once whatever file it came from."""
    key = hashlib.sha256(f"{reader.name}:{_CACHE_VERSION}:".encode() + png).hexdigest()
    folder = data_dir() / "_cache" / "formulas"
    path = folder / f"{key}.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))["latex"], True
        except (OSError, ValueError, KeyError):
            logger.warning("unreadable formula cache file, asking again: %s", path.name)
    latex = reader.read(png)
    folder.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps({"reader": reader.name, "latex": latex}, ensure_ascii=False))
    return latex, False


_read = read_cached     # the old private name, kept until the DOCX loader (PR #25) imports read_cached


def _settled(answer: str, readings: Sequence[str]) -> str | None:
    """The answer to write, or None when it is not the PDF's formula. It must have the letters and digits of one of
    the readings of the PDF's characters, each as many times (spaces, signs and order aside); if all it lacks is the
    equation's number at the end ("(7.6)"), the number is written after it: a reading that has the number saw it
    printed in the box."""
    letters = _letters(answer)
    for reading in readings:
        number = _NUMBER.search(reading)
        if number and _same(letters + _letters(number.group(1)), reading):
            return f"{answer} ({number.group(1)})"
    return answer if any(_same(letters, reading) for reading in readings) else None


def _same(letters: Counter, reading: str) -> bool:
    """Every letter and digit of the reading in the answer, as many times; a character the PDF does not name
    (UNNAMED, a math font's Ω or ∑) stands for at most one more letter of the answer."""
    named = _letters(reading)
    return not named - letters and sum((letters - named).values()) <= reading.count(UNNAMED)


def _letters(text: str) -> Counter:
    return Counter(c for c in unicodedata.normalize("NFKC", text) if c.isalnum())
