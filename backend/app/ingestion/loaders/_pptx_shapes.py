"""One python-pptx pass over a deck, for what Docling does not hand the PowerPoint loader.

- Which slides are hidden.
- Where each top-level shape starts (as a share of the slide height) and its largest font size, inherited the
  way PowerPoint does for a text box, so the loader can tell a title typed in a text box from the text under it.
- Each shape's box as python-pptx reports it (Docling uses the same numbers) and whether its text is set in a
  fixed-width font, so the loader can find a shape's paragraphs among Docling's and tell code from prose.
- Every shape on every slide, walked in the slide XML, groups and mc:AlternateContent included, with its own text,
  so the loader can audit where each shape's content went (audit() below).
- Text Docling never sees. python-pptx, and so Docling, skips every shape inside mc:AlternateContent, and PowerPoint
  wraps each text box holding an equation in one; those paragraphs are read here, with their boxes from the XML, and
  loaders/pptx.py makes them blocks. Each equation is written in the team's plain notation with its LaTeX kept
  (Docling's OMML converter, on plain letters, with the few forms it gets wrong repaired), as linear text where the
  converter fails. SmartArt text is read from the slide's diagram-data part.

The deck is opened once: python-pptx reads the zip once, and diagram parts come from the package already in memory.
Nothing here decides what becomes a block; loaders/pptx.py does.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from lxml import etree

from app.ingestion.cleaning.common import clean_text

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "a14": "http://schemas.microsoft.com/office/drawing/2010/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "dgm": "http://schemas.openxmlformats.org/drawingml/2006/diagram",
}
FRAME_KINDS = {
    "http://schemas.openxmlformats.org/drawingml/2006/table": "table",
    "http://schemas.openxmlformats.org/drawingml/2006/chart": "chart",
    "http://schemas.openxmlformats.org/drawingml/2006/diagram": "smartart",
    "http://schemas.openxmlformats.org/presentationml/2006/ole": "embedded object",
}
FOOTER_PLACEHOLDERS = {"ftr": "footer", "sldNum": "slide number", "dt": "date"}
TITLE_PLACEHOLDERS = {"title", "ctrTitle"}
BOOKKEEPING = {"nvGrpSpPr", "grpSpPr", "extLst"}         # children of a group that are not shapes
WORDS = re.compile(r"\w+")
MONOSPACE = re.compile(r"(?i)mono|courier|consolas|menlo|monaco|lucida console|code")   # Roboto Mono, Fira Code


def _q(name: str) -> str:
    prefix, local = name.split(":")
    return f"{{{NS[prefix]}}}{local}"


def _local(element: Any) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


# ================================================================ what one pass collects

@dataclass(frozen=True)
class Paragraph:
    text: str
    math_only: bool = False      # the paragraph is one equation and nothing else
    latex: tuple[str, ...] = ()  # the LaTeX of each equation in it, in order (none where the converter failed)


@dataclass(frozen=True)
class Shape:
    slide: int
    tag: str                     # for counts and logs, never text: "sp (text box)", "pic", "graphicFrame (chart)"
    kind: str                    # text, picture, connector, table, chart, smartart, embedded object, ink or unknown
    placeholder: str | None = None              # PowerPoint placeholder type: "title", "body", "ftr", ...
    paragraphs: tuple[Paragraph, ...] = ()      # text shapes: one per paragraph; tables: one per cell
    hidden_from_docling: bool = False           # inside mc:AlternateContent: python-pptx and Docling skip it
    has_equation: bool = False
    picture_fill: bool = False                  # a shape filled with a picture
    geometry: str = ""                          # a drawn shape's preset outline: "rect", "roundRect", "line"...
    top: float | None = None                    # top edge / slide height; None inside a group (own coordinates)
    size: float = 0.0                           # largest font size of its text, in points (0: no text)
    emu: tuple[int, int, int, int] | None = None    # left, top, width, height, as python-pptx and Docling read them
                                                    # (a hidden shape: from its own XML, groups carried out)
    monospace: bool = False                     # most of its text is in a fixed-width font

    @property
    def lines(self) -> list[str]:
        return [p.text for p in self.paragraphs if p.text.strip()]


@dataclass
class Slide:
    number: int                                 # Docling's numbering: hidden slides count
    hidden: bool = False
    shapes: list[Shape] = field(default_factory=list)
    notes: tuple[str, ...] = ()
    smartart: list[tuple[tuple[int, str], ...]] = field(default_factory=list)   # per frame: (depth, text) lines


@dataclass
class Deck:
    slides: list[Slide]

    @property
    def hidden_slides(self) -> set[int]:
        return {s.number for s in self.slides if s.hidden}


def read_deck(path: Path) -> Deck:
    from pptx import Presentation                      # imported here, like the loader's other heavy imports

    presentation = Presentation(str(path))
    height = presentation.slide_height or 1
    defaults = level_sizes(presentation.part._element.find(_q("p:defaultTextStyle")))
    slides = []
    for number, slide in enumerate(presentation.slides, start=1):
        facts = Slide(number, hidden=slide._element.get("show") in ("0", "false"))
        boxes = _boxes(slide.shapes)
        for element, hidden_from_docling, top_level in _walk(slide.shapes._spTree):
            shape = _shape(number, element, hidden_from_docling)
            emu = _xml_box(element) if hidden_from_docling else boxes.get(_shape_id(element))
            shape = replace(shape, top=_top(element, height) if top_level else None,
                            size=font_size(element, defaults), emu=emu, monospace=monospace(element))
            facts.shapes.append(shape)
            if shape.kind == "smartart":
                facts.smartart.append(_smartart_lines(slide.part, element))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
            paragraphs = slide.notes_slide.notes_text_frame.paragraphs
            facts.notes = tuple(t for t in (p.text.replace("\v", " ").strip() for p in paragraphs) if t)
        slides.append(facts)
    return Deck(slides)


def _walk(container: Any, hidden_from_docling: bool = False, top_level: bool = True):
    """Every shape element, groups opened. In mc:AlternateContent, the first mc:Choice is what PowerPoint shows.

    Yields (element, hidden from Docling, top level): a shape inside a group has its position in the group's
    own coordinates, so only top-level shapes get one.
    """
    for child in container:
        name = _local(child)
        if not name or name in BOOKKEEPING:
            continue
        if name == "grpSp":
            yield from _walk(child, hidden_from_docling, False)
        elif name == "AlternateContent":
            choice = child.find(_q("mc:Choice"))
            branch = choice if choice is not None else child.find(_q("mc:Fallback"))
            if branch is not None:
                yield from _walk(branch, True, top_level)
        else:
            yield child, hidden_from_docling, top_level


def _shape(slide: int, element: Any, hidden_from_docling: bool) -> Shape:
    name = _local(element)
    prefix = "alt:" if hidden_from_docling else ""
    if name == "sp":
        placeholder = element.find(f"{_q('p:nvSpPr')}/{_q('p:nvPr')}/{_q('p:ph')}")
        ph_type = placeholder.get("type", "obj") if placeholder is not None else None
        text_box = element.find(f"{_q('p:nvSpPr')}/{_q('p:cNvSpPr')}")
        detail = (f"placeholder {ph_type}" if ph_type else
                  "text box" if text_box is not None and text_box.get("txBox") in ("1", "true") else "shape")
        paragraphs = tuple(_paragraph(p) for p in element.iterfind(f"{_q('p:txBody')}/{_q('a:p')}"))
        geometry = element.find(f"{_q('p:spPr')}/{_q('a:prstGeom')}")
        return Shape(slide, f"{prefix}sp ({detail})", "text", ph_type, paragraphs, hidden_from_docling,
                     has_equation=element.find(f".//{_q('m:oMath')}") is not None,
                     picture_fill=element.find(f"{_q('p:spPr')}/{_q('a:blipFill')}") is not None,
                     geometry=geometry.get("prst", "") if geometry is not None else "")
    if name == "graphicFrame":
        data = element.find(f"{_q('a:graphic')}/{_q('a:graphicData')}")
        kind = FRAME_KINDS.get(data.get("uri") if data is not None else "", "unknown")
        cells = ()
        if kind == "table":
            cells = tuple(Paragraph(" ".join(_paragraph(p).text for p in cell.iterfind(f".//{_q('a:p')}")).strip())
                          for cell in element.iter(_q("a:tc")))
        return Shape(slide, f"{prefix}graphicFrame ({kind})", kind, paragraphs=cells,
                     hidden_from_docling=hidden_from_docling)
    kind = {"pic": "picture", "cxnSp": "connector", "contentPart": "ink"}.get(name, "unknown")
    return Shape(slide, f"{prefix}{name}", kind, hidden_from_docling=hidden_from_docling)


def _boxes(shapes: Any) -> dict[str, tuple[int, int, int, int]]:
    """Each shape's box by its id on the slide, as python-pptx reads it: a placeholder's comes from its layout."""
    found: dict[str, tuple[int, int, int, int]] = {}
    for shape in shapes:
        if getattr(shape, "shape_type", None) == 6:                     # a group: its shapes, not the group
            found.update(_boxes(shape.shapes))
        if None not in (shape.left, shape.top, shape.width, shape.height):
            found[str(shape.shape_id)] = (int(shape.left), int(shape.top), int(shape.width), int(shape.height))
    return found


def _xml_box(element: Any) -> tuple[int, int, int, int] | None:
    """A shape's box on the slide from its own XML, as left, top, width, height in EMU: for a shape inside
    mc:AlternateContent, which python-pptx never sees. Never looked up by id: ids are not unique on a slide (Docling's
    code says so), and the mc:Fallback copy repeats the id. Inside a group (a formula card: a rectangle and an
    equation box) the box is in the group's own units, so it is carried out through each group to the slide's."""
    box = _xfrm(element, "p:spPr")
    if box is None:
        return None
    (left, top, width, height), _ = box
    for group in element.iterancestors(_q("p:grpSp")):              # the innermost group first
        outer = _xfrm(group, "p:grpSpPr")
        if outer is None or outer[1] is None:
            return None
        (g_left, g_top, g_width, g_height), (own_left, own_top, own_width, own_height) = outer
        x, y = g_width / (own_width or g_width or 1), g_height / (own_height or g_height or 1)
        left, top = g_left + (left - own_left) * x, g_top + (top - own_top) * y
        width, height = width * x, height * y
    return round(left), round(top), round(width), round(height)


def _xfrm(element: Any, properties: str) -> tuple[tuple[int, ...], tuple[int, ...] | None] | None:
    """(left, top, width, height) of an a:xfrm, and a group's own (left, top, width, height) from a:chOff/a:chExt."""
    xfrm = element.find(f"{_q(properties)}/{_q('a:xfrm')}")
    if xfrm is None:
        return None
    off, ext, own_off, own_ext = (xfrm.find(_q(f"a:{name}")) for name in ("off", "ext", "chOff", "chExt"))
    if off is None or ext is None:
        return None
    box = (int(off.get("x", 0)), int(off.get("y", 0)), int(ext.get("cx", 0)), int(ext.get("cy", 0)))
    if own_off is None or own_ext is None:
        return box, None
    return box, (int(own_off.get("x", 0)), int(own_off.get("y", 0)), int(own_ext.get("cx", 0)),
                 int(own_ext.get("cy", 0)))


def _shape_id(element: Any) -> str | None:
    own = next((child for child in element if _local(child).startswith("nv")), None)
    names = own.find(_q("p:cNvPr")) if own is not None else None
    return names.get("id") if names is not None else None


def monospace(element: Any) -> bool:
    """Whether most of the shape's text runs are set in a fixed-width font: the run's own typeface, else its
    paragraph's default (deck A keeps it there), else the shape's list style for that level."""
    body = element.find(_q("p:txBody"))
    if body is None:
        return False
    style = body.find(_q("a:lstStyle"))
    faces: list[str] = []
    for p in body.iterfind(_q("a:p")):
        props = p.find(_q("a:pPr"))
        level = int(props.get("lvl", "0")) + 1 if props is not None else 1
        paragraph = _face(props.find(_q("a:defRPr")) if props is not None else None)
        listed = _face(style.find(f"{_q(f'a:lvl{level}pPr')}/{_q('a:defRPr')}")) if style is not None else None
        for run in p.iterfind(_q("a:r")):
            if (run.findtext(_q("a:t")) or "").strip():
                faces.append(_face(run.find(_q("a:rPr"))) or paragraph or listed or "")
    mono = sum(1 for face in faces if MONOSPACE.search(face))
    return bool(faces) and 2 * mono >= len(faces)


def _face(props: Any) -> str | None:
    latin = props.find(_q("a:latin")) if props is not None else None
    return latin.get("typeface") if latin is not None else None


def _top(element: Any, height: int) -> float | None:
    offset = element.find(f"{_q('p:spPr')}/{_q('a:xfrm')}/{_q('a:off')}")
    if offset is None:
        offset = element.find(f"{_q('p:xfrm')}/{_q('a:off')}")            # graphic frames keep it here
    return int(offset.get("y", "0")) / height if offset is not None else None


# ================================================================ font sizes, inherited as PowerPoint does

def level_sizes(style: Any) -> dict[int, float]:
    """Font size per list level (1-9), in points, from a list style (a:lstStyle or p:defaultTextStyle)."""
    sizes: dict[int, float] = {}
    if style is None:
        return sizes
    for level in range(1, 10):
        default = style.find(f"{_q(f'a:lvl{level}pPr')}/{_q('a:defRPr')}")
        if default is not None and default.get("sz"):
            sizes[level] = int(default.get("sz")) / 100
    return sizes


def font_size(element: Any, defaults: dict[int, float]) -> float:
    """The largest font size of a shape's text, in points.

    For each run: its own size (a:rPr sz), else its paragraph's default (a:pPr/a:defRPr sz, python-pptx's
    paragraph.font), else the shape's own list style for that level, else the presentation's default text style
    (p:defaultTextStyle), else 18 pt; then scaled by the shape's shrink-on-overflow factor (a:normAutofit).
    Placeholders inherit from their layout and master instead, which this does not follow: their titles are
    headings already.
    """
    body = element.find(_q("p:txBody"))
    if body is None:
        return 0.0
    own = level_sizes(body.find(_q("a:lstStyle")))
    autofit = body.find(f"{_q('a:bodyPr')}/{_q('a:normAutofit')}")
    scale = int(autofit.get("fontScale", "100000")) / 100000 if autofit is not None else 1.0
    largest = 0.0
    for p in body.iterfind(_q("a:p")):
        props = p.find(_q("a:pPr"))
        level = int(props.get("lvl", "0")) + 1 if props is not None else 1
        paragraph = props.find(_q("a:defRPr")) if props is not None else None
        fallback = (int(paragraph.get("sz")) / 100 if paragraph is not None and paragraph.get("sz")
                    else own.get(level, defaults.get(level, 18.0)))
        for run in p.iterfind(_q("a:r")):
            if not (run.findtext(_q("a:t")) or "").strip():
                continue
            props = run.find(_q("a:rPr"))
            size = int(props.get("sz")) / 100 if props is not None and props.get("sz") else fallback
            largest = max(largest, size * scale)
    return largest


def _paragraph(p: Any) -> Paragraph:
    """A paragraph's text as Docling writes it (runs, fields, line breaks as spaces), equations in the team's plain
    notation, and the LaTeX of each equation."""
    parts, math, words, latex = [], 0, 0, []
    for child in p:
        name = _local(child)
        if name in ("r", "fld"):
            text = "".join(t.text or "" for t in child.iter(_q("a:t")))
            parts.append(text)
            words += bool(text.strip())
        elif name == "br":
            parts.append(" ")
        elif child.tag == _q("a14:m"):                      # holds m:oMathPara or m:oMath
            text, found = _equation(child)
            parts.append(text)
            latex += found
            math += 1
    text = "".join(parts).replace("\v", " ").strip()
    return Paragraph(text, math_only=math > 0 and words == 0, latex=tuple(latex))


# ================================================================ equations (OMML): plain notation and LaTeX

def _equation(node: Any) -> tuple[str, list[str]]:
    """An a14:m in the team's plain notation on one line, and the LaTeX of each m:oMath in it. Where Docling's
    converter fails (it raises KeyError on a structure without its properties element), linear text and no LaTeX."""
    from docling.backend.docx.latex.omml import oMath2Latex      # imported here, like the loader's heavy imports

    from app.ingestion.latex_notation import latex_to_plain

    node = _math_letters(node)
    try:
        found = [repair_latex(str(oMath2Latex(math)).strip()) for math in node.iter(_q("m:oMath"))]
    except Exception:
        return linear_math(node), []
    lines = [line.strip() for latex in found for line in latex_to_plain(latex).splitlines() if line.strip()]
    return "; ".join(lines) or linear_math(node), found


def _math_letters(node: Any) -> Any:
    """A copy of the equation whose math-italic letters (U+1D400 to U+1D7FF: 𝑇, 𝑛, 𝛩, as PowerPoint and WPS save
    them) are plain letters. Docling's converter writes "\\mathit{T" for 𝑇 and never closes the brace, which breaks
    the LaTeX and the plain notation made from it. Italic h is saved as ℎ (U+210E) and needs nothing: the converter
    writes h."""
    node = copy.deepcopy(node)
    for t in node.iter(_q("m:t")):
        t.text = "".join(unicodedata.normalize("NFKC", c) if 0x1D400 <= ord(c) <= 0x1D7FF else c
                         for c in t.text or "")
    return node


_TEXT_SYMBOL = re.compile(r"\\text\{\s*\\(text[a-z]+)\s*\}")
_TEXT_SYMBOLS = {"textrightarrow": r"\rightarrow", "textleftarrow": r"\leftarrow", "textuparrow": r"\uparrow",
                 "textdownarrow": r"\downarrow", "textdiv": r"\div", "textperiodcentered": r"\cdot",
                 "textbullet": r"\bullet", "textellipsis": r"\ldots", "textdegree": r"^{\circ}", "textlnot": r"\neg"}
_BARE_FUNCTION = re.compile(r"(?<![\\A-Za-z])(log|ln|lg|exp|sin|cos|tan|sec|csc|cot|max|min|sup|inf|lim|gcd|det|arg)"
                            r"(?=[_^])")
_OPEN_DOUBLE_STRUCK = re.compile(r"\\mathbb\{([A-Z])(?!\})")
_NO_BAR = r"\genfrac{}{}{0pt}{}"


def repair_latex(latex: str) -> str:
    """The forms Docling's OMML converter writes wrong, in the form renderers and latex_to_plain() read: an arrow or
    a dot typed in an equation (\\text{ \\textrightarrow }, which shows in plain text as "\\textrightarrow"), a
    function with a subscript that lost its backslash (log_{2}n, plain "log_2n"), a binomial
    (\\genfrac{}{}{0pt}{}{n}{k}, plain "genfrac 0ptnk") and ℝ, ℕ, ℤ left open (\\mathbb{R). Counted on two real
    decks: 9 functions, 2 arrows, 2 binomials in 53 equations."""
    latex = _TEXT_SYMBOL.sub(lambda m: f" {_TEXT_SYMBOLS[m[1]]} " if m[1] in _TEXT_SYMBOLS else m[0], latex)
    latex = _BARE_FUNCTION.sub(r"\\\1", latex)
    latex = _OPEN_DOUBLE_STRUCK.sub(r"\\mathbb{\1}", latex)
    return _binomials(latex)


def _binomials(latex: str) -> str:
    """(\\genfrac{}{}{0pt}{}{n}{k}) -> \\binom{n}{k}; without brackets around it, a stack: {n \\atop k}."""
    out, at = [], 0
    while (start := latex.find(_NO_BAR, at)) >= 0:
        top, middle = _braced(latex, start + len(_NO_BAR))
        bottom, end = _braced(latex, middle) if top is not None else (None, middle)
        before = latex[at:start]
        if top is None or bottom is None:
            out.append(before + _NO_BAR)
            at = start + len(_NO_BAR)
            continue
        for opening, closing in ((r"\left(", r"\right)"), ("(", ")")):
            if before.rstrip().endswith(opening) and latex.startswith(closing, end):
                out.append(f"{before.rstrip()[:-len(opening)]}\\binom{{{top}}}{{{bottom}}}")
                end += len(closing)
                break
        else:
            out.append(f"{before}{{{top} \\atop {bottom}}}")
        at = end
    return "".join(out) + latex[at:]


def _braced(text: str, at: int) -> tuple[str | None, int]:
    """The inside of the {...} group that starts at `at`, and where it ends; (None, at) when there is none."""
    if not text.startswith("{", at):
        return None, at
    depth = 0
    for i in range(at, len(text)):
        if text[i] in "{}" and text[i - 1] != "\\":
            depth += 1 if text[i] == "{" else -1
            if depth == 0:
                return text[at + 1:i], i + 1
    return None, at


def linear_math(node: Any) -> str:
    """An equation as one line: x^2, (a+b)/c, sqrt(x), ∑_(i=1)^n i. Readable, not reversible: the fallback where
    Docling's converter fails."""
    if node.tag in (_q("a14:m"), _q("m:oMathPara")):
        return " ".join(linear_math(math) for math in node.iter(_q("m:oMath")))
    name = _local(node)
    if name == "t":
        return node.text or ""
    if name == "r":
        return "".join(t.text or "" for t in node.iter(_q("m:t")))
    part = {_local(child): child for child in node if _local(child)}
    get = lambda key: linear_math(part[key]) if key in part else ""        # noqa: E731
    if name == "f":
        return f"{_group(get('num'))}/{_group(get('den'))}"
    if name == "sSup":
        return f"{_group(get('e'))}^{_group(get('sup'))}"
    if name == "sSub":
        return f"{_group(get('e'))}_{_group(get('sub'))}"
    if name == "sSubSup":
        return f"{_group(get('e'))}_{_group(get('sub'))}^{_group(get('sup'))}"
    if name == "sPre":
        return f"_{_group(get('sub'))}^{_group(get('sup'))}{_group(get('e'))}"
    if name == "rad":
        degree = get("deg")
        return f"root({degree})({get('e')})" if degree else f"sqrt({get('e')})"
    if name == "nary":
        symbol = _value(node, "m:naryPr/m:chr", "∫")
        limits = (f"_{_group(get('sub'))}" if get("sub") else "") + (f"^{_group(get('sup'))}" if get("sup") else "")
        return f"{symbol}{limits} {get('e')}"
    if name == "d":
        begin, end = _value(node, "m:dPr/m:begChr", "("), _value(node, "m:dPr/m:endChr", ")")
        separator = _value(node, "m:dPr/m:sepChr", "|")
        return begin + separator.join(linear_math(e) for e in node.iterfind(_q("m:e"))) + end
    if name == "func":
        argument = get("e")
        return get("fName") + (argument if argument.startswith("(") else f"({argument})")
    if name == "limLow":
        return f"{get('e')}_{_group(get('lim'))}"
    if name == "limUpp":
        return f"{get('e')}^{_group(get('lim'))}"
    if name == "bar":
        return f"bar({get('e')})"
    if name == "acc":
        return f"{get('e')}{_value(node, 'm:accPr/m:chr', chr(0x302))}"
    if node.tag == _q("m:m"):                              # a matrix
        rows = [", ".join(linear_math(e) for e in row.iterfind(_q("m:e"))) for row in node.iterfind(_q("m:mr"))]
        return "[" + "; ".join(rows) + "]"
    if name == "eqArr":
        return "; ".join(linear_math(e) for e in node.iterfind(_q("m:e")))
    return "".join(linear_math(child) for child in node if not _local(child).endswith("Pr"))


def _group(text: str) -> str:
    return text if len(text) <= 1 or re.fullmatch(r"[\w.]+", text) else f"({text})"


def _value(node: Any, path: str, default: str) -> str:
    found = node.find("/".join(_q(step) for step in path.split("/")))
    return found.get(_q("m:val"), default) if found is not None else default


# ================================================================ SmartArt text

def _smartart_lines(slide_part: Any, frame: Any) -> tuple[tuple[int, str], ...]:
    """The text of one SmartArt graphic, in tree order: (depth, text), depth 1 for the top level."""
    relation = frame.find(f".//{_q('dgm:relIds')}")
    if relation is None or relation.get(_q("r:dm")) is None:
        return ()
    try:
        data = etree.fromstring(slide_part.related_part(relation.get(_q("r:dm"))).blob)
    except (KeyError, etree.XMLSyntaxError):
        return ()
    points = {pt.get("modelId"): pt for pt in data.iterfind(f"{_q('dgm:ptLst')}/{_q('dgm:pt')}")}
    children: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for link in data.iterfind(f"{_q('dgm:cxnLst')}/{_q('dgm:cxn')}"):
        if link.get("type", "parOf") == "parOf":
            children[link.get("srcId")].append((int(link.get("srcOrd", "0")), link.get("destId")))
    lines: list[tuple[int, str]] = []
    seen: set[str] = set()

    def visit(model_id: str, depth: int) -> None:
        if model_id in seen or model_id not in points:
            return
        seen.add(model_id)
        point = points[model_id]
        text = " ".join(_paragraph(p).text for p in point.iterfind(f"{_q('dgm:t')}/{_q('a:p')}")).strip()
        if text and point.get("type", "node") in ("node", "asst"):
            lines.append((max(depth, 1), text))
        for _, child in sorted(children[model_id]):
            visit(child, depth + 1)

    for model_id, point in points.items():
        if point.get("type") == "doc":
            visit(model_id, 0)
    for model_id in points:                               # text never reached from the root: keep it, flat
        visit(model_id, 1)
    return tuple(lines)


# ================================================================ the coverage audit

@dataclass(frozen=True)
class Entry:
    slide: int
    tag: str            # the shape type, never its text
    bucket: str         # "extracted", "skipped:<reason>" or "unknown"


def audit(deck: Deck, blocks: list, dropped: list[str], title: str) -> list[Entry]:
    """Put every shape (and each slide's notes) in exactly one bucket by comparing its text with the blocks."""
    text_on: dict[int, list[str]] = defaultdict(list)
    cells: dict[int, set[str]] = defaultdict(set)              # numbers that came back as a row of cells
    for b in blocks:
        text_on[b.loc.slide] += [norm(b.text), *(norm(h) for h in b.heading_path[1:])]   # a label in the path
        if b.extra.get("origin") == "number cells":
            cells[b.loc.slide].update(b.text.split())
    dropped_lines = {norm(t) for t in dropped}
    charts = Counter(b.loc.slide for b in blocks if b.kind == "table" and b.figure_id)   # a chart's data table
    smartart = Counter(b.loc.slide for b in blocks if b.extra.get("origin") == "smartart")
    entries = []
    for slide in deck.slides:
        here, seen = text_on.get(slide.number, []), Counter()
        for shape in slide.shapes:
            seen[shape.kind] += 1
            if shape.kind == "chart":
                bucket = "extracted" if charts[slide.number] >= seen["chart"] else "skipped:chart without data"
            elif shape.kind == "smartart":
                bucket = "extracted" if smartart[slide.number] >= seen["smartart"] else "skipped:smartart"
            else:
                bucket = _bucket(shape, here, dropped_lines, title, cells[slide.number])
            entries.append(Entry(slide.number, shape.tag, bucket))
        if slide.notes:
            wanted = [n for n in map(norm, slide.notes) if n]
            found = all(_found(n, here) for n in wanted)
            entries.append(Entry(slide.number, "notes", "extracted" if found else "unknown"))
    return entries


SKIPPED_KINDS = {"picture": "picture", "connector": "connector", "embedded object": "embedded object", "ink": "ink"}


def _found(line: str, blocks_here: list[str]) -> bool:
    return any(line in block for block in blocks_here)


def _bucket(shape: Shape, here: list[str], dropped: set[str], title: str, cells: set[str]) -> str:
    if shape.kind in SKIPPED_KINDS:
        return f"skipped:{SKIPPED_KINDS[shape.kind]}"
    if shape.kind not in ("text", "table"):
        return "unknown"
    if shape.placeholder in FOOTER_PLACEHOLDERS:
        return f"skipped:{FOOTER_PLACEHOLDERS[shape.placeholder]}"
    if not shape.lines:
        return "skipped:picture fill" if shape.picture_fill else "skipped:empty"
    wanted = [n for n in map(norm, shape.lines) if n]
    if not wanted:                                       # only digits or symbols, as clean_text() drops them
        return "extracted" if all(line.strip() in cells for line in shape.lines) else "skipped:no words"
    missing = [n for n in wanted if not _found(n, here)]
    if not missing:
        return "extracted"
    if all(n in dropped for n in missing):
        return "skipped:repeated footer"
    if shape.placeholder in TITLE_PLACEHOLDERS and same_words(" ".join(shape.lines), title):
        return "skipped:deck title"
    if shape.hidden_from_docling:
        return "skipped:alternate content" + (" (equation)" if shape.has_equation else "")
    return "unknown"


def norm(text: str) -> str:
    """Text as compared by the audit: clean_text() (as to_blocks() applies it), spaces collapsed, case folded."""
    return " ".join(clean_text(text).split()).casefold()


def same_words(a: str, b: str) -> bool:
    return WORDS.findall(a.lower()) == WORDS.findall(b.lower())


def summary(entries: list[Entry]) -> list[str]:
    """Numbers only: counts by bucket, then by bucket and shape type, then every unknown by slide and type."""
    out = [f"shapes {len(entries)} | " + " | ".join(f"{bucket} {n}" for bucket, n in
                                                     sorted(Counter(e.bucket for e in entries).items()))]
    for (bucket, tag), n in sorted(Counter((e.bucket, e.tag) for e in entries).items()):
        out.append(f"  {bucket:<36} {tag:<36} {n}")
    out += [f"  UNKNOWN slide {e.slide}: {e.tag}" for e in entries if e.bucket == "unknown"]
    return out