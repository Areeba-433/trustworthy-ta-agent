"""Math the PDF prints that Docling's text loses: symbol names, exponents and indexes.

- symbols: a math font that does not say which character each of its shapes is gives Docling the shape's name
  instead: "Theta1(N log N)" for Θ(N log N), "Omega1" for Ω, "Delta1" for Δ, and "a114" for a bullet
  (DataStructures.pdf: 200 blocks). A student who asks about Θ finds nothing. restore_symbols() writes the
  character. The Symbol font's pieces of long arrows and big brackets, and its sans-serif ©, ® and ™, have no
  character of their own: the PDF's text has the private-use code Adobe's glyph list gives them, which shows as
  a box (the OOP book: U+F8E7, the shaft of an arrow "←", 36 times in 9 blocks). restore_symbols() writes the
  nearest character: "←⎯⎯⎯", "©".
- scripts: the PDF prints an exponent smaller and higher than the text, an index smaller and lower; the text layer
  has only the characters, so N² became "N 2" and X^(A+B) "X A+B" (DataStructures.pdf page 71 on: 60 blocks with
  O(N 2) alone). mark_scripts() finds each raised or lowered run of characters in the PDF, by its size and
  baseline, and writes it with a caret or an underscore, as mark_exponents() does for powers of ten:
  "O(N^2)", "X^(A+B)", "log_2 N".

Both leave code alone: a listing rebuilt from the PDF has its own characters, and "a114" or "N2" there is code.
A private-use code is no character of any listing, so it is written in code too.
Docling's code label is checked, though: a block it called code (and that was not rebuilt from the PDF) is code
only when its text has a sign only code has: ; { } // /* or a keyword (the code-sign check, Experiment 1: 120 of
120 hand-labelled blocks right). One with none gets its scripts: the sum on DataStructures.pdf page 313, a
sentence with T1(N) on page 71. One with a sign is left alone: that book prints C++'s "^" as a small raised "∧",
and "a ∧ i" in a listing's comment would become "a^∧ i".
"""
import ctypes
import logging
import math
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from app.ingestion.contract import Block

logger = logging.getLogger(__name__)

_GREEK = dict(zip("Alpha Beta Gamma Delta Epsilon Zeta Eta Theta Iota Kappa Lambda Mu Nu Xi Omicron Pi Rho Sigma "
                  "Tau Upsilon Phi Chi Psi Omega".split(), zip("ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ", "αβγδεζηθικλμνξοπρστυφχψω")))
# a math font's names for the Greek letters: "Omega" alone is the ohm sign's name, so the font adds a 1
_SYMBOLS = {f"{name}1": big for name, (big, _) in _GREEK.items()} | \
           {f"{name.lower()}1": small for name, (_, small) in _GREEK.items()}
_SYMBOL = re.compile(r"\b(" + "|".join(_SYMBOLS) + r")\b")
# the Symbol font's shapes that have no character, by the private-use code of Adobe's glyph list (U+F8E5 to U+F8FE):
# radicalex, arrowvertex, arrowhorizex, registersans, copyrightsans, trademarksans, then the pieces of big brackets
_SYMBOL_FONT = str.maketrans(dict(zip(map(chr, range(0xF8E5, 0xF8FF)), "‾⏐⎯®©™⎛⎜⎝⎡⎢⎣⎧⎨⎩⎪⎮⎞⎟⎠⎤⎥⎦⎫⎬⎭", strict=True)))
_BULLET_NAME = re.compile(r"\ba114\b\s?")    # the bullet's name; Docling already starts the list item with "- "
_FROM_PDF = "pdf_text"                       # extra["lines_from"] of a code block rebuilt from the PDF's characters

_KINDS = {"paragraph", "list_item", "caption", "formula", "table"}
_CODE_SIGN = re.compile(r"[;{}]|//|/\*|\b(return|if|for|while|int|void|bool|class|struct|template|typename|const|"
                        r"include|public|private|auto|double|string|vector)\b")
_SMALLER = 0.9          # a script's letters are at most this size of the text's (DataStructures.pdf: 7.6 of 9.9)
_RAISED = (0.2, 0.8)    # text sizes: how much higher than the text's baseline an exponent's stands (there: 0.36)
_LOWERED = (0.08, 0.5)  # text sizes: how much lower an index's stands (there: 0.15)
_UNDER = (0.08, 0.8)    # text sizes: how much lower a fraction's denominator stands (there: 0.36, under "1" of ½)
_GAP = (-0.3, 0.8)      # text sizes: the space between a script and the character before it
_WORD = 0.25            # sizes: a gap this wide is a space
_LINE = 0.8            # text sizes: baselines further apart than this are different lines
_NEW_LINE = 10.0        # text sizes: a character this far left of the one before starts a new line
_AHEAD = 12             # characters to look ahead for a line's text when a small one starts the line
_COVER = 0.6           # a run and a character of the text that overlap by this share of the narrower one's width
_LEVEL = 0.05           # text sizes: characters whose baselines differ by less stand on one line
_BEFORE, _AFTER = 6, 3  # characters that must match around a script, so it is found in the right place
_MARKS = {"′", "″", "‴", "'", "∗", "*", "⋆", "†", "‡", "°"}   # raised marks that need no caret
_FUNCTIONS = {"log", "lg", "ln", "exp", "sin", "cos", "tan", "max", "min", "lim", "mod", "sup", "inf"}
_SAME = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-", "−": "-"})
UNNAMED = "\x00"        # a character the PDF does not name (a math font's Ω): matches any one character


@dataclass(frozen=True)
class _Run:
    before: str        # the characters just before it, spaces left out
    script: str        # the raised or lowered characters; a fraction's numerator
    kind: str          # "^" raised, "_" lowered, "/" a fraction
    after: str         # the characters just after it
    under: str = ""    # a fraction's denominator


@dataclass(frozen=True)
class _Glyph:
    text: str
    left: float
    right: float
    base: float        # the baseline's height on the page, in points
    size: float        # the letters' size on the page, in points


def restore_symbols(blocks: Sequence[Block]) -> list[Block]:
    """The same blocks; a Greek letter's name ("Theta1") becomes the letter, a bullet's name ("a114") goes, or
    becomes "•" inside a line, and a Symbol-font private-use code becomes its character (U+F8E9 -> "©"). The
    heading path gets the same, as the heading's own text does."""
    out, changed = [], 0
    for block in blocks:
        text = block.text.translate(_SYMBOL_FONT)
        if not (block.kind == "code" and block.extra.get("lines_from") == _FROM_PDF):
            text = _restored(text)
        path = block.heading_path[:1] + [_restored(name) for name in block.heading_path[1:]]
        if (text and text != block.text) or path != block.heading_path:
            changed += 1
            block = block.model_copy(update={"text": text or block.text, "heading_path": path})
        out.append(block)
    logger.info("symbol names: characters restored in %d blocks", changed)
    return out


def _restored(text: str) -> str:
    """`text` with its symbol names and private-use codes written as their characters."""
    return _bullets(_SYMBOL.sub(lambda m: _SYMBOLS[m.group(1)], text.translate(_SYMBOL_FONT)))


def _bullets(text: str) -> str:
    """The bullet's name goes where the item starts (Docling already wrote "- "), and is a bullet inside a line."""
    if not _BULLET_NAME.search(text):
        return text
    return _BULLET_NAME.sub(lambda m: "" if m.string[:m.start()].strip() in ("", "-") else "• ", text).strip()


def mark_scripts(blocks: Sequence[Block], path: Path) -> list[Block]:
    """The same blocks; in text, a run of characters the PDF raises gets a caret (N^2, X^(A+B)), one it lowers an
    underscore (log_2 N), a small stacked fraction a slash (1/2). The pages of those blocks are read once each."""
    wanted = {page for b in blocks if _may_hold_scripts(b) for page in _pages(b)}
    if not wanted:
        return list(blocks)
    pdf = pdfium.PdfDocument(str(path))
    try:
        runs = {page: _runs(page_glyphs(pdf, page)) for page in sorted(wanted) if 1 <= page <= len(pdf)}
    finally:
        pdf.close()
    out, marked = [], 0
    used: set[tuple[int, int]] = set()          # (page, run): a run is one place on the page, so it marks one block
    for block in blocks:
        if _may_hold_scripts(block):
            free = [((page, n), run) for page in _pages(block) for n, run in enumerate(runs.get(page, []))
                    if (page, n) not in used]
            text, taken = _marked(block.text, free)
            used |= taken
            if text != block.text:
                marked += 1
                block = block.model_copy(update={"text": text})
        out.append(block)
    logger.info("exponents and indexes: marked in %d blocks", marked)
    return out


def has_code_sign(text: str) -> bool:
    """; { } // /* or a C++ keyword: what a block Docling called code needs to be code (Experiment 1)."""
    return _CODE_SIGN.search(text) is not None


def code_label_wrong(block: Block) -> bool:
    """Docling called the block code, but it has no sign of code (the sum on page 313) and the PDF did not show it
    as a listing (rebuilt from its code font)."""
    return block.kind == "code" and block.extra.get("lines_from") != _FROM_PDF and not has_code_sign(block.text)


def _may_hold_scripts(block: Block) -> bool:
    """A text block, or one Docling called code that is no code."""
    return bool(block.loc.page) and (block.kind in _KINDS or code_label_wrong(block))


def _pages(block: Block) -> range:
    return range(block.loc.page, (block.loc.page_end or block.loc.page) + 1)


def page_glyphs(pdf: pdfium.PdfDocument, page_no: int) -> list[_Glyph]:
    """The page's characters with their baseline and size. A PDF can set the size in the font (12 Tf) or in the
    text's matrix (1 Tf, then 9.9 times): the size on the page is the font's size times the matrix's height."""
    page = pdf[page_no - 1]
    textpage = page.get_textpage()
    try:
        glyphs = []
        x, y, matrix = ctypes.c_double(), ctypes.c_double(), pdfium_c.FS_MATRIX()
        count = textpage.count_chars()
        whole = textpage.get_text_range(0, count)        # one call for the page's text, when it has one per char
        for i in range(count):
            text = whole[i] if len(whole) == count else textpage.get_text_range(i, 1)
            if not text or text.isspace() or unicodedata.category(text[0]) == "Cc":
                if (text and text.isspace()) or pdfium_c.FPDFText_IsGenerated(textpage.raw, i):
                    glyphs.append(_Glyph(" ", 0, 0, 0, 0))   # a space, or a line break pdfium adds
                    continue
                text = UNNAMED                               # a shape its font does not name: a math font's ′ or ∑
            pdfium_c.FPDFText_GetCharOrigin(textpage.raw, i, ctypes.byref(x), ctypes.byref(y))
            size = pdfium_c.FPDFText_GetFontSize(textpage.raw, i)
            if pdfium_c.FPDFText_GetMatrix(textpage.raw, i, ctypes.byref(matrix)):
                size *= math.hypot(matrix.c, matrix.d)
            left, _, right, _ = textpage.get_charbox(i, loose=True)
            glyphs.append(_Glyph(text, left, right, y.value, size))
        return glyphs
    finally:
        textpage.close()
        page.close()


def _runs(glyphs: Sequence[_Glyph]) -> list[_Run]:
    """Each raised or lowered run of characters on the page, in the page's order. A character is a script when it
    is smaller than the text before it, right after the character before it, and its baseline stands higher or
    lower by part of the text's size; a run goes on while its characters stay so. A raised run after a space with
    a lowered one under it is a fraction (½, 17/10 in DataStructures.pdf page 482); a number raised at the end of
    a word is a footnote's mark ("B-tree³"), not an exponent, and is left as it is."""
    chars: list[tuple[_Glyph, str | None]] = []
    text_glyph: _Glyph | None = None                     # the last character of the text itself
    visible = [glyph for glyph in glyphs if glyph.text.strip()]
    starts: set[int] = set()                             # runs that start a line: only a fraction can
    for k, glyph in enumerate(visible):
        if text_glyph is not None and chars and glyph.size <= _SMALLER * text_glyph.size and \
                (chars[-1][0].right - glyph.left) / text_glyph.size > _NEW_LINE:
            line = next((g for g in visible[k + 1:k + 1 + _AHEAD] if g.size * _SMALLER >= glyph.size and
                         abs(g.base - glyph.base) <= _LINE * g.size), None)
            if line is not None:                         # a small character starts the line: measure it against
                text_glyph = line                        # the line's text, not the line above (page 482: 17/10)
                kind = _kind(glyph, text_glyph, chars, line_start=True)
                if kind is not None:
                    starts.add(len(chars))
                chars.append((glyph, kind))
                continue
        kind = _kind(glyph, text_glyph, chars) if text_glyph is not None and chars else None
        if kind is None and chars and chars[-1][1] is not None and glyph.size <= _SMALLER * text_glyph.size and \
                abs(glyph.base - text_glyph.base) > _LEVEL * text_glyph.size and \
                _GAP[0] <= (glyph.left - chars[-1][0].right) / text_glyph.size <= _GAP[1]:
            kind = "?"                                   # small and off the line, next to a script: its own script
        if kind is None:
            text_glyph = glyph
        chars.append((glyph, kind))
    runs, i = [], 0
    while i < len(chars):
        kind, end = chars[i][1], i
        while kind is not None and end + 1 < len(chars) and chars[end + 1][1] == kind:
            end += 1
        if kind is not None and (kind == "?" or _stacked(chars, i, end) or _nested(chars, i, end)):
            i = end + 1                                  # ∑'s limits (DataStructures.pdf page 81); N^(log_2 3)
            continue
        if kind == "^" and i > 0:
            under = end + 1
            while under < len(chars) and chars[under][1] == "/":
                under += 1
            before = "".join(g.text for g, _ in chars[max(0, i - _BEFORE):i])
            after = "".join(g.text for g, _ in chars[under:under + _AFTER])
            if under > end + 1:
                runs.append(_Run(before, _spelled(chars[i:end + 1]), "/", after, _spelled(chars[end + 1:under])))
            elif i not in starts and not _footnote(chars, i, end):
                runs.append(_Run(before, _spelled(chars[i:end + 1]), "^", after))
            end = under - 1
        elif kind == "_" and i > 0:
            runs.append(_Run("".join(g.text for g, _ in chars[max(0, i - _BEFORE):i]), _spelled(chars[i:end + 1]),
                             "_", "".join(g.text for g, _ in chars[end + 1:end + 1 + _AFTER])))
        i = end + 1
    return runs


def _kind(glyph: _Glyph, text: _Glyph, chars: list[tuple[_Glyph, str | None]], line_start: bool = False) -> str | None:
    """ "^", "_", "/" (under a raised run after a space: a fraction's denominator) or None for the text itself. At
    a line's start there is no character before it to be next to: only a raised character counts (a numerator)."""
    if line_start:
        shift = (glyph.base - text.base) / text.size
        return "^" if _RAISED[0] <= shift <= _RAISED[1] else None
    if glyph.size > _SMALLER * text.size:
        return None
    size = text.size
    last, last_kind = chars[-1]
    shift = (glyph.base - text.base) / size
    if last_kind == "/" and abs(glyph.base - last.base) <= _LEVEL * size and \
            _GAP[0] <= (glyph.left - last.right) / size <= _GAP[1]:
        return "/"                                       # the denominator goes on
    if last_kind == "^" and _UNDER[0] <= -shift <= _UNDER[1]:
        start = len(chars) - 1
        while start > 0 and chars[start - 1][1] == "^":
            start -= 1
        top = [g for g, _ in chars[start:]]
        if glyph.left < max(g.right for g in top) and glyph.right > min(g.left for g in top):
            before = chars[start - 1][0] if start > 0 else None
            spaced = before is None or (top[0].left - before.right) / size > _WORD or \
                (before.right - top[0].left) / size > _NEW_LINE     # after a space, or first on its line
            return "/" if spaced else "_"                # under the raised run: a fraction, or x with both scripts
    if not _GAP[0] <= (glyph.left - last.right) / size <= _GAP[1]:
        return None
    if _RAISED[0] <= shift <= _RAISED[1]:
        return "^"
    if _LOWERED[0] <= -shift <= _LOWERED[1]:
        return "_"
    return None


def _nested(chars: Sequence[tuple[_Glyph, str | None]], start: int, end: int) -> bool:
    """A script with a script of its own next to it ("N" raised to "log" with a lowered 2, page 489): written as
    one run it would read wrong, so it is left as it is."""
    end_fraction = end
    while end_fraction + 1 < len(chars) and chars[end_fraction + 1][1] == "/":
        end_fraction += 1
    return any(0 <= n < len(chars) and chars[n][1] == "?" for n in (start - 1, end_fraction + 1))


def _stacked(chars: Sequence[tuple[_Glyph, str | None]], start: int, end: int) -> bool:
    """The run stands above or below a character of the text next to it, as a big operator's limits do: the two
    overlap by most of the narrower one's width."""
    left, right = min(g.left for g, _ in chars[start:end + 1]), max(g.right for g, _ in chars[start:end + 1])
    for n in (start - 1, end + 1):
        if 0 <= n < len(chars) and chars[n][1] is None:
            other = chars[n][0]
            overlap = min(right, other.right) - max(left, other.left)
            if overlap > _COVER * min(right - left, other.right - other.left):
                return True
    return False


def _spelled(chars: Sequence[tuple[_Glyph, str | None]]) -> str:
    text = chars[0][0].text
    for (left, _), (glyph, _) in pairwise(chars):
        text += (" " if glyph.left - left.right > _WORD * glyph.size else "") + glyph.text
    return text


def _footnote(chars: Sequence[tuple[_Glyph, str | None]], start: int, end: int) -> bool:
    """A raised number right after a sentence's end or a comma, or right after a word of three or more small letters
    that is not a function ("log² N" is an exponent): a footnote's mark ("B-tree³", "generated.³")."""
    if not all(g.text.isdigit() for g, _ in chars[start:end + 1]):
        return False
    if chars[start - 1][0].text in ".,;:!?":
        return True
    word, i = "", start - 1
    while i >= 0 and chars[i][1] is None and chars[i][0].text.isalpha() and \
            (i == start - 1 or chars[i + 1][0].left - chars[i][0].right <= _WORD * chars[i][0].size):
        word, i = chars[i][0].text + word, i - 1
    return len(word) >= 3 and word.islower() and word not in _FUNCTIONS


def _marked(text: str, runs: Sequence[tuple[tuple[int, int], _Run]]) -> tuple[str, set[tuple[int, int]]]:
    """`text` with each of the runs found in it written as a script: where the characters before, the script and
    the characters after follow each other in the text (spaces aside), an exponent gets a caret and an index an
    underscore, both losing the space before them; a fraction is written numerator/denominator. Also the keys of
    the runs it wrote.

    A run is one place on the page, so it is written once: at its first place in the text not taken by another run.
    Spaces are left out of the matching (Docling's spacing around a script is unreliable), so two places can read
    alike: DataStructures.pdf page 22 prints log_A B (A lowered) above log AB (no script), and both read "logAB".
    The block that comes first takes the run, the PDF's own order."""
    if not runs:
        return text, set()
    squeezed, where = _squeezed(text)
    edits: dict[tuple[int, int], str] = {}
    taken: set[tuple[int, int]] = set()
    for key, run in runs:
        parts = [run.script, run.under] if run.kind == "/" else [run.script]
        core = _edge(run.before, at_end=False) + "".join(f"({_pattern(p)})" for p in parts)
        matches = list(re.finditer(core + _edge(run.after, at_end=True), squeezed))
        if not matches and run.kind == "/" and len(run.before) == _BEFORE:
            core = _pattern(run.before) + "".join(f"({_pattern(p)})" for p in parts)
            for after in (run.after[:1], ""):            # a fraction with a character the PDF lost after it (page
                found = list(re.finditer(core + _pattern(after), squeezed))   # 482: "1/7 + ϵ", no ϵ): all the
                if len(found) == 1:                      # characters before it and fewer after, found only once
                    matches = found
                    break
        for match in matches:
            start, end = match.start(1), match.end(len(parts))
            if start == 0 or where[start - 1] == where[start] or (end < len(where) and where[end - 1] == where[end]):
                continue                                 # inside a character the spelling made two (ﬁ -> fi)
            first, after = where[start - 1] + 1, where[end] if end < len(where) else len(text)
            spelled = [" ".join(text[where[match.start(n)]:where[match.end(n) - 1] + 1].split())
                       for n in range(1, len(parts) + 1)]
            if run.kind == "/":
                written = (" " if text[first].isspace() else "") + "/".join(_part(p) for p in spelled)
            elif all(c in _MARKS for c in spelled[0]):
                written = spelled[0]                     # a prime or star is raised anyway: R′, log* N
            else:
                written = run.kind + (spelled[0] if len(spelled[0]) == 1 or re.fullmatch(r"-?\d+", spelled[0])
                                      or _wrapped(spelled[0]) else f"({spelled[0]})")
            if after < len(text) and text[after - 1].isspace() and text[after] not in ")]},.;:!?":
                written += " "
            if (first, after) in edits:
                continue                                 # another run of the same characters took this place
            edits[(first, after)] = written
            taken.add(key)
            break
    for (start, end), written in sorted(edits.items(), reverse=True):
        if all(not (s < end and start < e) for s, e in edits if (s, e) != (start, end)):
            text = text[:start] + written + text[end:]
    return text, taken


def _wrapped(text: str) -> bool:
    """Inside one pair of brackets already: "(k)"."""
    if not (text.startswith("(") and text.endswith(")")):
        return False
    depth = 0
    for n, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and n < len(text) - 1:
            return False
    return True


def _part(text: str) -> str:
    return text if re.fullmatch(r"-?[\w.]+", text) or _wrapped(text) else f"({text})"


def _squeezed(text: str) -> tuple[str, list[int]]:
    """The text without white space and in one spelling (ﬁ as fi, curly quotes straight), and for each of its
    characters the index in `text` it comes from."""
    out, where = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).translate(_SAME):
            if not c.isspace():
                out.append(c)
                where.append(i)
    return "".join(out), where


def _pattern(chars: str) -> str:
    """A pattern for characters from the PDF, spaces left out; one the PDF does not name matches any character."""
    squeezed, _ = _squeezed("".join(UNNAMED if _unnamed(c) else c for c in chars))
    return "".join("." if c == UNNAMED else re.escape(c) for c in squeezed)


def _edge(chars: str, at_end: bool) -> str:
    """A pattern for the characters around a run. They can reach past the block (the next block starts the line):
    then the part inside it is enough, where the block ends or starts."""
    squeezed, _ = _squeezed(chars)
    if at_end:
        tries = [_pattern(squeezed[:n]) + ("$" if n < len(squeezed) else "") for n in range(len(squeezed), -1, -1)]
    else:
        tries = [("^" if n < len(squeezed) else "") + _pattern(squeezed[-n:]) for n in range(len(squeezed), 0, -1)]
    return "(?:" + "|".join(tries) + ")"


def _unnamed(ch: str) -> bool:
    return ch == "�" or unicodedata.category(ch) in ("Co", "Cc", "Cn")
