"""Run Docling on a file. One converter per format, built once, and each result kept, because Docling is slow."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING

from docling.datamodel.base_models import ConversionStatus, DoclingComponentType, InputFormat
from docling.datamodel.pipeline_options import (HeadingHierarchyOptions, PdfPipelineOptions, TableFormerMode,
                                                TableStructureOptions)
from docling_core.types.doc import DoclingDocument

from app.ingestion import messages
from app.ingestion.documents import FileRefused
from app.ingestion.storage import cache_path, note_stage, write_text_atomic

if TYPE_CHECKING:                          # for type hints only: the real import waits until it's needed
    from docling.document_converter import DocumentConverter

logger = logging.getLogger("tta.ingestion")

PARSER = "docling"
PARSER_VERSION = version("docling")        # saved in parsed.json: which Docling read each file
# A safety net for a stuck file, not a speed target. Measured on the whole OOP book (1038 pages, CPU only, 31 Oct
# 2026): Docling stopped at 3600 s with 1004 pages done, 3.6 s a page. Two hours give such a book twice its time.
PDF_TIMEOUT_SECONDS = 7200.0

_FORMATS = {"pdf": InputFormat.PDF, "docx": InputFormat.DOCX, "pptx": InputFormat.PPTX}


def pdf_options() -> PdfPipelineOptions:
    """Our PDF settings. Defaults are written out too, so a Docling upgrade can't change them quietly."""
    return PdfPipelineOptions(
        do_ocr=False,                      # digital files only (the pre-check refuses scans); OCR is the slowest
        do_table_structure=True,
        # ACCURATE: on the OOP book's hardest tables it fixed most wrong cells (docs/ingestion/pdf-table-mode.md)
        table_structure_options=TableStructureOptions(mode=TableFormerMode.ACCURATE),
        heading_hierarchy_options=HeadingHierarchyOptions(enabled=True),   # levels from bookmarks and "5.3"
        do_code_enrichment=False,          # an extra model per code block: only if listings lose structure
        do_formula_enrichment=False,       # slow; to_blocks() takes the words Docling read for a formula instead
        generate_page_images=False,        # less memory; the original PDF is kept to show pages later
        generate_picture_images=False,
        document_timeout=PDF_TIMEOUT_SECONDS,
    )


@lru_cache(maxsize=None)
def get_converter(source_type: str) -> DocumentConverter:
    """The converter for one format. Built on first use and kept, so its loaded models are reused."""
    if source_type not in _FORMATS:
        raise ValueError(f"Docling doesn't read {source_type!r} files here")
    from docling.document_converter import DocumentConverter, PdfFormatOption   # slow import: only when needed

    fmt = _FORMATS[source_type]
    options = ({fmt: PdfFormatOption(pipeline_options=pdf_options(), backend=pdf_backend())}
               if fmt is InputFormat.PDF else {})
    return DocumentConverter(allowed_formats=[fmt], format_options=options)


def pdf_backend() -> type:
    """How Docling reads our PDFs: docling-parse's words, pdfium's page pictures (see app/ingestion/pdf_backend.py).
    Imported only when needed: it loads docling-parse."""
    from app.ingestion.pdf_backend import DoclingParseWordsPdfiumPages

    return DoclingParseWordsPdfiumPages


@dataclass(frozen=True)
class Conversion:
    document: DoclingDocument
    problems: tuple[str, ...] = ()         # passed on to parsed_document(problems=...)
    from_cache: bool = False


def convert(path: Path, source_type: str, file_sha256: str | None = None) -> Conversion:
    """Docling's result in our words. With the file's hash, a result from an earlier run is reused.

    A broken file raises FileRefused; a crash in Docling raises RuntimeError.
    """
    cached = cache_file(file_sha256, source_type) if file_sha256 else None
    if cached is not None and cached.exists():
        try:
            conversion = Conversion(DoclingDocument.load_from_json(cached), from_cache=True)
            note_stage(docling_from_cache=True)
            return conversion
        except (OSError, ValueError):      # a damaged cache file must never stop ingestion
            logger.warning("unreadable cache file, reading the original again: %s", cached.name)
    note_stage(docling_from_cache=False)
    conversion = _run_docling(path, source_type)
    if cached is not None and not conversion.problems:      # keep complete results only
        write_text_atomic(cached, json.dumps(conversion.document.export_to_dict()))
    return conversion


def cache_file(file_sha256: str, source_type: str) -> Path:
    """Where a file's Docling result is kept. The name changes with Docling, docling-core or our settings."""
    return cache_path(file_sha256, PARSER, PARSER_VERSION, variant=settings_fingerprint(source_type))


def settings_fingerprint(source_type: str) -> str:
    """12 characters that change whenever docling-core or our settings for this format change, the PDF reader too."""
    # serialize_as_any: Docling types some options as a base class (table_structure_options is one), and without it
    # pydantic writes only the base class's fields: the table mode was left out of the name
    # the time limit is left out too: only complete results are kept, so it never changes one
    settings = ({**pdf_options().model_dump(exclude={"accelerator_options", "document_timeout"}, serialize_as_any=True),
                 "backend": pdf_backend().__qualname__} if source_type == "pdf" else {})
    text = json.dumps([source_type, version("docling-core"), settings], sort_keys=True, default=_json_fallback)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _json_fallback(item: object) -> object:
    """For values JSON can't write. Sets are sorted, because their order changes from run to run."""
    if isinstance(item, (set, frozenset)):
        return sorted(item, key=str)
    if isinstance(item, Enum):
        return item.value
    return str(item)


def _run_docling(path: Path, source_type: str) -> Conversion:
    result = get_converter(source_type).convert(path, raises_on_error=False)
    status = result.status
    if status == ConversionStatus.SUCCESS:
        return Conversion(result.document)
    if status == ConversionStatus.PARTIAL_SUCCESS:     # e.g. the timeout hit: keep what was read, and say so
        logger.warning("docling partial: %s: %s", path.name, [e.error_message for e in result.errors])
        return Conversion(result.document, (messages.PARTIAL,))
    if status == ConversionStatus.SKIPPED:             # Docling found another format inside: slides named .docx
        raise FileRefused(messages.TYPE_MISMATCH)
    if any(e.component_type == DoclingComponentType.USER_INPUT for e in result.errors):
        raise FileRefused(messages.UNREADABLE)         # the file itself is broken
    raise RuntimeError(f"Docling {status.value} on {path.name}: {[e.error_message for e in result.errors]}")
