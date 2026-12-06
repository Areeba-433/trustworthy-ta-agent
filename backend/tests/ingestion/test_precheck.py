import pypdfium2 as pdfium
import pytest

from app.core.config import settings
from app.ingestion import messages
from app.ingestion.precheck import SUPPORTED_EXTENSIONS, UnsupportedFileType, precheck
from conftest import write_pdf


def test_digital_pdf_is_accepted(digital_pdf):
    result = precheck(digital_pdf)
    assert result.ok
    assert result.source_type == "pdf"
    assert result.pages_total == 3
    assert result.scanned_pages == []


def test_scanned_pdf_is_refused_with_a_clear_message(scanned_pdf):
    result = precheck(scanned_pdf)
    assert not result.ok
    assert result.reason == messages.SCANNED_PDF


def test_book_with_a_picture_cover_is_accepted(make_pdf):
    result = precheck(make_pdf(scanned=1, text=4))      # 1 page in 5 has no text: exactly at the limit
    assert result.ok
    assert result.scanned_pages == [1]                  # listed, so the loader can skip it and say so


def test_mostly_scanned_pdf_is_refused(make_pdf):
    result = precheck(make_pdf(scanned=2, text=3))      # 2 pages in 5 have no text: over the limit
    assert not result.ok
    assert result.reason == messages.SCANNED_PDF


def _picture_slides(tmp_path, pages: int, cover: float):
    """Wide pages with no text, each one picture covering `cover` of the page: slides made of screenshots."""
    width, height = 960, 540
    side = (cover * width * height) ** 0.5
    picture = (b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8"
               b" /Length 4 >>\nstream\n\x00\x80\x80\xff\nendstream")
    draw = f"q {side * 1.25:.1f} 0 0 {side * 0.8:.1f} 100 50 cm /Im0 Do Q"
    return write_pdf(tmp_path / "slides.pdf", [draw] * pages, mediabox=(0, 0, width, height), images=[picture])


def test_slides_that_are_pictures_are_listed_but_not_refused(tmp_path):
    """A deck of screenshots: each slide a screenshot covering 36-46% of its wide page, no text at all."""
    result = precheck(_picture_slides(tmp_path, pages=7, cover=0.4))
    assert result.ok
    assert result.scanned_pages == [1, 2, 3, 4, 5, 6, 7]       # the loader warns about them


def test_pages_that_a_picture_fills_are_still_a_scan(tmp_path):
    result = precheck(_picture_slides(tmp_path, pages=7, cover=0.6))
    assert not result.ok
    assert result.reason == messages.SCANNED_PDF


def test_a_small_picture_on_a_page_without_text_is_no_scan(tmp_path):
    assert precheck(_picture_slides(tmp_path, pages=3, cover=0.2)).scanned_pages == []



def _drawn_letters(shapes: int) -> str:
    """A page whose "letters" are filled shapes, one per letter, and no text: what "Print to PDF" made of a web page."""
    return "\n".join(f"{72 + 6 * (n % 80)} {760 - 12 * (n // 80)} 4 8 re f" for n in range(shapes))


_TEXT = "BT /F1 12 Tf 72 720 Td (A page of the book with enough letters to count as text.) Tj ET"


def test_a_pdf_whose_letters_are_drawn_as_shapes_is_refused(tmp_path):
    """A study guide printed with "Microsoft Print to PDF": 39 pages, 419 to 3373 shapes each, not one letter.
    Docling, with OCR off, found 4 figures and no text, and the file was called "ok"."""
    result = precheck(write_pdf(tmp_path / "guide.pdf", [_drawn_letters(450)] * 5))
    assert not result.ok
    assert result.reason == messages.DRAWN_TEXT_PDF


def test_one_drawn_page_in_five_is_listed_not_refused(tmp_path):
    result = precheck(write_pdf(tmp_path / "book.pdf", [_drawn_letters(450)] + [_TEXT] * 4))
    assert result.ok
    assert result.scanned_pages == [1]                  # the loader says it has no readable text


def test_a_simple_drawing_on_a_page_without_text_is_no_problem(tmp_path):
    """A diagram of boxes and arrows draws tens of shapes, not hundreds; our test books' text-less pages draw 0 to 3."""
    assert precheck(write_pdf(tmp_path / "diagram.pdf", [_drawn_letters(40)] + [_TEXT] * 2)).scanned_pages == []


def test_blank_page_is_not_treated_as_a_scan(tmp_path):
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(595, 842)
    path = tmp_path / "blank.pdf"
    pdf.save(str(path))
    assert precheck(path).scanned_pages == []


def test_renamed_file_is_caught(tmp_path):
    fake = tmp_path / "notes.pdf"
    fake.write_bytes(b"PK\x03\x04 actually a zip file")
    result = precheck(fake)
    assert not result.ok
    assert result.reason == messages.TYPE_MISMATCH


@pytest.mark.parametrize("name", ["setup.exe", "scan.tif", "scan.tiff", "old.doc", "old.ppt",
                                  "photo.png", "photo.jpg", "photo.jpeg"])
def test_unsupported_types_are_refused(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"anything")
    with pytest.raises(UnsupportedFileType):
        precheck(path)


def test_supported_types_match_the_upload_page():
    # If this fails, the list of types changed: update the upload page text too.
    assert set(SUPPORTED_EXTENSIONS) == {".pdf", ".docx", ".pptx", ".mp3", ".m4a", ".wav",
                                         ".cpp", ".h", ".hpp", ".txt", ".md"}


def test_audio_has_its_own_size_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_MAX_FILE_MB", 0)
    monkeypatch.setattr(settings, "AUDIO_MAX_FILE_MB", 1)
    audio = tmp_path / "lecture.mp3"
    audio.write_bytes(b"x" * 1000)
    assert precheck(audio).ok
    text = tmp_path / "notes.txt"
    text.write_bytes(b"x" * 1000)
    result = precheck(text)
    assert not result.ok
    assert result.reason == messages.TOO_LARGE