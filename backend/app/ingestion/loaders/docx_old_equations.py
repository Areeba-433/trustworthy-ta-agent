"""Old Word equations (Equation Editor 3.0, MathType): found in the Word file, read with Mathpix. Owner: Areeba.

Such an equation is an embedded object (o:OLEObject, ProgID Equation.3 or Equation.DSMT4) with a preview picture
(v:imagedata, often WMF/EMF). Docling sees only the picture, so the equation itself is lost. Here:

  find_old_equations()  each one in the body, in reading order: its preview picture, where it stands (inline in a
                        sentence or on a line of its own, and the words of the paragraph it goes after) and, when it
                        can be worked out for sure, the Docling picture it became
  read_old_equations()  each preview picture sent to Mathpix (app.ingestion.mathpix), the same reader and answer
                        cache as PDF formulas, so a file is paid for once; None for each one not read

The loader (docx.py) puts each equation read in as a formula block, like a PDF formula after Mathpix. Without a
reader (FORMULA_OCR off, the default) nothing is sent, and the teacher is told the equations can't be read.
"""
import io
import logging
from dataclasses import dataclass

from PIL import Image

from app.ingestion.mathpix import FormulaReadError, ReaderUnavailable
from app.ingestion.pdf_formulas import Reader, read_cached
from app.ingestion.storage import note_stage

logger = logging.getLogger(__name__)

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_P, _T, _TBL, _SDT, _CONTENT = (f"{{{_W}}}p", f"{{{_W}}}t", f"{{{_W}}}tbl", f"{{{_W}}}sdt", f"{{{_W}}}sdtContent")
_DRAWING, _OBJECT = f"{{{_W}}}drawing", f"{{{_W}}}object"
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"
_OLE_OBJECT = "{urn:schemas-microsoft-com:office:office}OLEObject"
_REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_TEXTBOX = ("txbxContent", "textbox", "txbx")
_OLD_EQUATION = "equation."             # ProgID: Equation.3 (Equation Editor 3.0), Equation.DSMT4 (MathType)
_DPI = 300                              # a WMF/EMF preview drawn this sharp, so small scripts stay readable


@dataclass
class OldEquation:
    after: str | None           # letters of the paragraph it goes after: its own (inline) or the one before it
    inline: bool                # inside a sentence; else on a line of its own
    preview: bytes | None       # the preview picture as stored in the file (WMF, EMF, PNG ...)
    picture: int | None = None  # Docling's #/pictures/N for it, only when the count of pictures agrees


def _letters(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _in_textbox(element) -> bool:
    return any(str(a.tag).rsplit("}", 1)[-1] in _TEXTBOX for a in element.iterancestors())


def _is_old_equation(element) -> bool:
    ole = element.find(f".//{_OLE_OBJECT}")
    return ole is not None and (ole.get("ProgID") or "").casefold().startswith(_OLD_EQUATION)


def _paragraphs(body):
    """The body's paragraphs Docling walks one by one (also inside content controls), and whether the count of
    Docling pictures is still sure: a table or a text box with a picture in it makes it unsure from there on."""
    for element in body:
        if element.tag == _P:
            yield element
        elif element.tag == _SDT and (content := element.find(_CONTENT)) is not None:
            yield from _paragraphs(content)
        elif element.tag == _TBL and next(element.iter(_BLIP, _IMAGEDATA, _DRAWING), None) is not None:
            yield None                                  # pictures in a table: Docling's numbering is not followed


def find_old_equations(word) -> tuple[list[OldEquation], int]:
    """The old equations of a python-docx Document's body, in reading order, and how many Docling pictures the
    body should give (-1 when unsure). after="" means before any words (it goes first); an equation in a table or
    text box counts, but has no place (after=None), so it is not read."""
    body = word.element.body
    related = word.part.related_parts
    found: list[OldEquation] = []
    pictures, sure, last_words = 0, True, None
    for paragraph in _paragraphs(body):
        if paragraph is None:
            sure = False
            continue
        if any(_in_textbox(e) for e in paragraph.iter(_BLIP, _IMAGEDATA, _DRAWING)):
            sure = False
        words = _letters("".join(t.text or "" for t in paragraph.iter(_T) if not _in_textbox(t)))
        blips = [e for e in paragraph.iter(_BLIP) if not _in_textbox(e)]
        vml = [e for e in paragraph.iter(_IMAGEDATA) if not _in_textbox(e)]
        drawings = [e for e in paragraph.iter(_DRAWING) if not _in_textbox(e)]
        # Docling's order (msword_backend._walk_linear): pictures with a blip, else VML pictures, else drawings
        if blips:
            pictures += len(blips)
        elif vml:
            for imagedata in vml:
                holder = next(imagedata.iterancestors(_OBJECT), None)
                if holder is not None and _is_old_equation(holder):
                    part = related.get(imagedata.get(_REL_ID) or "")
                    found.append(OldEquation(after=words or last_words or "", inline=bool(words),
                                             preview=part.blob if part is not None else None,
                                             picture=pictures if sure else None))
                pictures += 1
        elif drawings:
            sure = False                                # charts and shapes: Docling's count depends on LibreOffice
        for holder in paragraph.iter(_OBJECT):          # an old equation without a preview picture
            if _is_old_equation(holder) and holder.find(f".//{_IMAGEDATA}") is None and not _in_textbox(holder):
                found.append(OldEquation(after=words or last_words or "", inline=bool(words), preview=None))
        if words:
            last_words = words
    in_tables = sum(_is_old_equation(o) for o in body.iter(_OBJECT)) - len(found)
    found += [OldEquation(after=None, inline=False, preview=None)] * max(0, in_tables)
    return found, pictures if sure else -1


def _png(preview: bytes | None, docling_image) -> bytes | None:
    """The preview as a PNG for Mathpix: drawn from the file's own picture (Pillow draws WMF/EMF on Windows), else
    the picture Docling made of it (LibreOffice), else None."""
    image = None
    if preview:
        try:
            image = Image.open(io.BytesIO(preview))
            if image.format in ("WMF", "EMF"):
                image.load(dpi=_DPI)
            image.load()
        except Exception:                               # not drawable here (WMF/EMF off Windows)
            image = None
    if image is None and docling_image is not None:
        image = docling_image
    if image is None:
        return None
    if image.mode not in ("RGB", "L"):
        background = Image.new("RGB", image.size, "white")    # a see-through preview on white, as Word shows it
        background.paste(image, mask=image.convert("RGBA").getchannel("A"))
        image = background
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def read_old_equations(equations: list[OldEquation], docling_images: dict[int, object],
                       reader: Reader | None) -> list[str | None]:
    """Each equation's LaTeX, or None when it was not read (no reader, no place, no picture, Mathpix said no)."""
    out: list[str | None] = [None] * len(equations)
    if reader is None or not equations:
        note_stage(old_equations=len(equations), old_equations_read=0)
        return out
    stopped = False
    for n, equation in enumerate(equations):
        if stopped or equation.after is None:
            continue
        png = _png(equation.preview, docling_images.get(equation.picture))
        if png is None:
            logger.info("old equation %d: its preview picture can't be drawn here", n + 1)
            continue
        try:
            out[n], _ = read_cached(reader, png)
        except ReaderUnavailable as error:
            logger.warning("formula reader stopped: %s", error)
            stopped = True
        except FormulaReadError as error:               # NotAFormula is one too
            logger.info("old equation %d not read: %s", n + 1, error)
    note_stage(old_equations=len(equations), old_equations_read=sum(x is not None for x in out))
    return out
