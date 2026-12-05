"""Cheap checks that decide which loader gets a file. No AI models; milliseconds per page."""
import time
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from app.core.config import settings
from app.ingestion import messages
from app.ingestion.cleaning.common import garbage_share
from app.ingestion.contract import PrecheckResult, SourceType

SUPPORTED_EXTENSIONS: dict[str, SourceType] = {
    ".pdf": "pdf", ".docx": "docx", ".pptx": "pptx",
    ".mp3": "audio", ".m4a": "audio", ".wav": "audio",
    ".cpp": "code", ".h": "code", ".hpp": "code",
    ".txt": "text", ".md": "text",
}
_MAGIC: dict[str, tuple[bytes, ...]] = {            # the signature each file type starts with
    "pdf": (b"%PDF",),
    "docx": (b"PK\x03\x04",),
    "pptx": (b"PK\x03\x04",)
}
MIN_LETTERS_PER_PAGE = 25      # starting values: tune them on real samples later
SCANNED_IMAGE_SHARE = 0.5      # almost no text and pictures over half the page: a scanned page
PICTURE_PAGE_SHARE = 0.3       # almost no text and pictures over this much: its text is in a picture. A slide made of
                               # a screenshot in white margins covers 36-46% of its wide page: listed like a scan, but
                               # never a reason to refuse the file (teachers' slides; real scans fill their page)
LARGE_IMAGE_SHARE = 0.3
GARBAGE_MAX = 0.15
UNREADABLE_SHARE_MAX = 0.2     # more than 1 page in 5 without readable text: treat the file as a scan and refuse it
                               # (a book's picture cover or a few full-page figures stay under this)

class UnsupportedFileType(ValueError):
    pass


def precheck(path: Path) -> PrecheckResult:
    start = time.perf_counter()
    source_type = SUPPORTED_EXTENSIONS.get(path.suffix.lower())
    if source_type is None:
        raise UnsupportedFileType(path.suffix)
    result = _check(path, source_type)
    result.seconds = round(time.perf_counter() - start, 4)
    return result


def _fail(source_type: SourceType, reason: str) -> PrecheckResult:
    return PrecheckResult(source_type=source_type, ok=False, reason=reason)


def _check(path: Path, source_type: SourceType) -> PrecheckResult:
    limit_mb = settings.AUDIO_MAX_FILE_MB if source_type == "audio" else settings.INGESTION_MAX_FILE_MB
    if path.stat().st_size > limit_mb * 1024 * 1024:
        return _fail(source_type, messages.TOO_LARGE)
    expected = _MAGIC.get(source_type)
    if expected:
        with path.open("rb") as f:
            if not f.read(8).startswith(expected):
                return _fail(source_type, messages.TYPE_MISMATCH)
    if source_type == "pdf":
        return _check_pdf(path)
    return PrecheckResult(source_type=source_type)


def _image_share(page) -> float:
    """How much of the page (0 to 1) is covered by pictures."""
    width, height = page.get_size()
    if not width or not height:
        return 0.0
    covered = 0.0
    for obj in page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=2):
        left, bottom, right, top = obj.get_bounds()
        covered += max(0.0, right - left) * max(0.0, top - bottom)
    return min(1.0, covered / (width * height))


def _check_pdf(path: Path) -> PrecheckResult:
    try:
        pdf = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as err:
        password = "password" in str(err).lower()
        return _fail("pdf", messages.PASSWORD_PROTECTED if password else messages.UNREADABLE)
    scanned, garbage, large = [], [], []
    scans = 0
    try:
        total = len(pdf)
        for i in range(total):
            page = pdf[i]
            text = page.get_textpage().get_text_range()
            letters = sum(ch.isalnum() for ch in text)        # counts Urdu letters too
            share = _image_share(page)
            if letters < MIN_LETTERS_PER_PAGE and share >= PICTURE_PAGE_SHARE:
                scanned.append(i + 1)                        # almost no text, a big picture: no readable text
                scans += share >= SCANNED_IMAGE_SHARE        # mostly picture: a scan
            elif letters >= MIN_LETTERS_PER_PAGE and garbage_share(text) > GARBAGE_MAX:
                garbage.append(i + 1)                        # has text, but it's broken
            if share >= LARGE_IMAGE_SHARE:
                large.append(i + 1)
    finally:
        pdf.close()
    if total and (scans + len(garbage)) / total > UNREADABLE_SHARE_MAX:   # mostly scanned pages or broken text
        return _fail("pdf", messages.SCANNED_PDF if scans >= len(garbage) else messages.GARBLED_PDF)
    return PrecheckResult(                  # a few unreadable pages are listed so the loader can skip and report them
        source_type="pdf", pages_total=total,
        scanned_pages=scanned, garbage_pages=garbage, large_image_pages=large,
    )