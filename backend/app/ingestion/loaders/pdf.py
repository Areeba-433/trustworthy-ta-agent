"""PDF loader (owner: Minahil). Docling reads the book. On Docling's result: remove_chapter_tabs() takes the decoration
on the page edges out, remove_contents_and_index() the contents and index pages, remove_running_heads() a
front-matter running head Docling read as a heading ("xviii Preface"), add_missed_pictures() adds a
picture for each image of the PDF that Docling left out entirely (a code screenshot it took for text),
link_figure_labels() gives a picture the "FIGURE 2.3" label Docling read as a heading or left loose,
join_caption_lines() gives a caption back its description line, and split_long_headings() cuts a heading Docling
made of a whole region back to the heading. respace_headings() puts back the spaces Docling lost between a heading's
words ("8.6 RandomNumbers"). list_headings() makes list items of the bullet points Docling took for
headings, false_headings() gives listing captions, numbered questions and lines in the code font Docling took for
headings their own kind ("Listing 3.4: variable.cpp", "#include <iomanip>"), set_heading_levels() puts each
heading under the bigger ones by its size, name_chapters() calls each chapter's heading after the PDF's bookmark
("Chapter 9: Inheritance"), remove_chapter_outlines() leaves out the outline on a chapter's first page ("IN THIS
CHAPTER", entries with printed page numbers), and title_page_heading() makes a paragraph of the book's title when
it would head every section ("Fundamentals of"). Then to_blocks() makes blocks,
restore_code_lines() gives code listings their lines back and tells code from sentences by font,
remove_page_lines() takes out the lines printed in the margin of most pages that Docling left in the text (PF1.pdf's
footer "©2015 Richard L. Halterman"), mark_exponents() keeps the exponent of a power of ten ("10^308"),
restore_symbols() writes a math symbol Docling got only the name or a private-use code of ("Theta1" -> "Θ",
U+F8E9 -> "©"), mark_scripts() keeps every
other exponent, index and small fraction ("O(N^2)", "A_1", "1/2"), read_formulas() has a display formula with
stacked parts read from its picture when FORMULA_OCR is on ("S = 1/(1 - A)"), order_by_position() puts what
stands higher on a page first,
drop_blank_page_notes() takes "This page intentionally left blank" out, theorem_labels() makes a paragraph of a
theorem's label Docling read as a heading ("Proof", "Lemma 7.2"),
as_slides() keeps one heading per slide when the PDF is slides (every page wider than tall) and keep_line_breaks()
gives a slide's paragraphs their lines back ("Scope" points, one per line), join_page_listings()
makes one block of a listing that a page break cut in two (not in slides: each slide's code is its own), and
mark_figures() notes where each figure is, so an answer can show it.

The title comes from the file's name (teachers upload a file, nothing more), as document_title() makes it for
every format: "Lecture 5.pptx.pdf" is "Lecture 5", not "Lecture 5.pptx". The title starts every chunk's heading
path, so it is embedded with every chunk and shown with every answer's source."""
from pathlib import Path

from app.ingestion import messages
from app.ingestion.contract import ParsedDocument, PrecheckResult, ResourceMeta
from app.ingestion.converter import PARSER, PARSER_VERSION, convert
from app.ingestion.docling_blocks import to_blocks
from app.ingestion.documents import document_title, parsed_document, picture_findings
from app.ingestion.pdf_code import restore_code_lines
from app.ingestion.pdf_exponents import mark_exponents
from app.ingestion.mathpix import formula_reader
from app.ingestion.pdf_figures import join_caption_lines, link_figure_labels, mark_figures
from app.ingestion.pdf_formulas import read_formulas
from app.ingestion.pdf_furniture import (remove_chapter_outlines, remove_chapter_tabs, remove_contents_and_index,
                                         remove_page_lines, remove_running_heads)
from app.ingestion.pdf_headings import respace_headings, split_long_headings
from app.ingestion.pdf_images import add_missed_pictures
from app.ingestion.pdf_labels import drop_blank_page_notes, theorem_labels
from app.ingestion.pdf_math import mark_scripts, restore_symbols
from app.ingestion.pdf_order import order_by_position
from app.ingestion.pdf_slides import as_slides, is_slides, keep_line_breaks
from app.ingestion.pdf_structure import (false_headings, join_page_listings, list_headings, name_chapters,
                                        set_heading_levels, title_page_heading)
from app.ingestion.registry import register
from app.ingestion.storage import Timer


@register("pdf", heavy=True)
def load(path: Path, meta: ResourceMeta) -> ParsedDocument:
    timer = Timer()
    with timer("docling"):
        conversion = convert(path, "pdf", meta.file_sha256)
    if conversion.from_cache:              # say so, or a cached run looks like a very fast Docling
        timer.seconds["docling_cache"] = timer.seconds.pop("docling")
    title = document_title(meta.file_name, "pdf")
    with timer("chapter_tabs"):
        remove_chapter_tabs(conversion.document, path)
    with timer("contents"):
        remove_contents_and_index(conversion.document)
    with timer("running_heads"):
        remove_running_heads(conversion.document)
    with timer("missed_pictures"):
        add_missed_pictures(conversion.document, path)
    with timer("figure_labels"):
        link_figure_labels(conversion.document)
    with timer("captions"):
        join_caption_lines(conversion.document)
    with timer("headings"):
        split_long_headings(conversion.document, path)
    with timer("heading_spaces"):
        respace_headings(conversion.document, path)
    with timer("list_headings"):
        list_headings(conversion.document)
    with timer("false_headings"):
        false_headings(conversion.document, path)
    with timer("heading_levels"):
        set_heading_levels(conversion.document, path)
    with timer("chapters"):
        name_chapters(conversion.document, path)
    with timer("outlines"):
        remove_chapter_outlines(conversion.document)
    with timer("title_heading"):
        title_page_heading(conversion.document)
    with timer("blocks"):
        blocks = to_blocks(conversion.document, "pdf", title)
    with timer("code_lines"):
        blocks = restore_code_lines(blocks, conversion.document, path)
    with timer("page_lines"):
        blocks = remove_page_lines(blocks, conversion.document, path)
    with timer("exponents"):
        blocks = mark_exponents(blocks, path)
    with timer("symbols"):
        blocks = restore_symbols(blocks)
    with timer("scripts"):
        blocks = mark_scripts(blocks, path)
    with timer("formulas"):
        blocks, formula_notes = read_formulas(blocks, conversion.document, path, formula_reader())
    with timer("order"):
        blocks = order_by_position(blocks, conversion.document)
    with timer("labels"):
        blocks = theorem_labels(drop_blank_page_notes(blocks))
    with timer("slides"):
        blocks = as_slides(blocks, conversion.document)
    with timer("line_breaks"):
        blocks = keep_line_breaks(blocks, conversion.document, path)
    with timer("page_listings"):
        if not is_slides(conversion.document):            # a slide's code is its own: no page break cut it
            blocks = join_page_listings(blocks)
    with timer("figures"):
        blocks = mark_figures(blocks, conversion.document)
    problems, notes = page_findings(meta.precheck)
    doc = parsed_document(
        meta, title=title, blocks=blocks, parser=PARSER, parser_version=PARSER_VERSION,
        units_total=meta.precheck.pages_total, problems=[*conversion.problems, *problems],
        notes=[*notes, *formula_notes],
    )
    doc.quality.seconds_taken.update(timer.seconds)
    return doc


def page_findings(pre: PrecheckResult) -> tuple[list[str], list[str]]:
    """What the pre-check found on single pages, as (problems, notes).

    Garbled text can lead to wrong answers: a problem. A picture-only page (often just the cover) holds nothing
    to search, and our scope is the text of digital files: a note. But a file with more of them than the pre-check
    lets a scan have (slides made of screenshots) is mostly unanswerable: a problem, so the teacher sees it at once.
    The picture rule is the shared picture_findings(), so a deck gets the same status as a PDF or a PPTX.
    """
    problems, notes = picture_findings("Pages", pre.scanned_pages, pre.pages_total)
    if pre.garbage_pages:
        problems.insert(0, messages.hard_to_read(pre.garbage_pages))
    return problems, notes
