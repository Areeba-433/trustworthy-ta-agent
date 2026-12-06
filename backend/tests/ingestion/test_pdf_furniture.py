"""remove_chapter_tabs(): the chapter tab on a page's edge ("9 INHERITANCE") never becomes course content; nor do
the contents and index pages, a chapter's outline, a front-matter running head, or a footer printed on most pages."""
from collections import Counter

from docling_core.types.doc import (BoundingBox, CoordOrigin, DocItemLabel, DoclingDocument, ProvenanceItem,
                                    TableCell, TableData)

from app.ingestion.converter import Conversion
from app.ingestion.dispatcher import ingest_file
from app.ingestion.docling_blocks import to_blocks
from app.ingestion.loaders import pdf
from app.ingestion.pdf_furniture import (chapter_tabs, page_lines, remove_chapter_outlines, remove_chapter_tabs,
                                         remove_page_lines, remove_running_heads, tab_characters)
from conftest import write_pdf


# Where Docling puts an item, in points from the page's top-left corner, as it measures
_COLUMN = BoundingBox(l=72, t=130, r=500, b=150, coord_origin=CoordOrigin.TOPLEFT)     # the page's own text


def _prov(page: int, box: BoundingBox = _COLUMN) -> ProvenanceItem:
    return ProvenanceItem(page_no=page, bbox=box, charspan=(0, 0))


def _on_tab(path) -> ProvenanceItem:
    """An item made of the tab: Docling's box is the tab's own."""
    return _prov(1, chapter_tabs(path)[1].box)


def _to_tab(path) -> ProvenanceItem:
    """An item of the text column that Docling merged with the tab: its box reaches from the column to the tab."""
    tab = chapter_tabs(path)[1].box
    return _prov(1, BoundingBox(l=72, t=tab.t, r=tab.r, b=tab.b, coord_origin=CoordOrigin.TOPLEFT))


def _texts(doc: DoclingDocument) -> list[str]:
    return [b.text for b in to_blocks(doc, "pdf", "OOP book")]


def test_the_tab_is_found_on_its_page_only_with_where_it_stands(chapter_tab_pdf):
    tabs = chapter_tabs(chapter_tab_pdf)
    assert list(tabs) == [1] and tabs[1].letters == Counter("9INHERITANCE")
    box = tabs[1].box                                    # the right edge; the turned title and the "9" above it
    assert 540 < box.l < box.r < 565 and 355 < box.t < 375 and 455 < box.b < 470
    assert tabs[1].page_height == 842


def test_where_the_tab_stands_is_measured_from_the_visible_page(make_chapter_tab_pdf):
    """The OOP book's pages start at (54, 55): Docling measures from there, so the tab's box must too."""
    usual = chapter_tabs(make_chapter_tab_pdf())[1].box
    moved = chapter_tabs(make_chapter_tab_pdf(corner=(54, 55)))[1].box
    assert [round(v, 1) for v in (moved.l, moved.t, moved.r, moved.b)] == \
           [round(v, 1) for v in (usual.l, usual.t, usual.r, usual.b)]


def test_turned_text_inside_the_page_is_not_a_tab(make_chapter_tab_pdf):
    """Like the label "Not allowed" turned on its side inside Figure 9.7: part of the content."""
    assert chapter_tabs(make_chapter_tab_pdf(x=300)) == {}


def test_the_tab_as_a_paragraph_or_a_heading_is_left_out_but_only_on_its_page(chapter_tab_pdf):
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "Inheritance lets a class reuse another class.", prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "9", prov=_on_tab(chapter_tab_pdf))
    doc.add_heading("INHERITANCE", level=1, prov=_on_tab(chapter_tab_pdf))
    doc.add_text(DocItemLabel.TEXT, "9 INHERITANCE", prov=_prov(2))         # page 2 has no tab: real text
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 2
    assert _texts(doc) == ["Inheritance lets a class reuse another class.", "9 INHERITANCE"]


def test_capitals_made_of_the_tab_s_letters_elsewhere_on_the_page_are_content(chapter_tab_pdf):
    """Book page 71: CHARVARS prints "A" and "B", on a page whose tab is "2 C++ PROGRAMMING BASICS". Both letters
    are in the tab, but they stand in the page's own text, not on the tab."""
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "The output looks like this:", prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "I", prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "9 INHERITANCE", prov=_prov(1))         # the tab's words, as a line of the text
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0
    assert _texts(doc) == ["The output looks like this:", "I", "9 INHERITANCE"]


def test_text_in_ordinary_letters_is_never_taken_for_the_tab(chapter_tab_pdf):
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "inheritance", prov=_on_tab(chapter_tab_pdf))   # same letters, small ones
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0
    assert _texts(doc) == ["inheritance"]


def test_with_a_tab_in_ordinary_letters_a_real_heading_with_its_words_is_kept(make_chapter_tab_pdf):
    """Only text in capitals is taken for a tab: throwing away a real heading would be worse than keeping a tab."""
    path = make_chapter_tab_pdf("Inheritance")
    doc = DoclingDocument(name="b")
    doc.add_heading("Inheritance", level=1, prov=_on_tab(path))
    assert remove_chapter_tabs(doc, path) == 0


def test_a_code_listing_loses_the_tab_at_its_end_and_nothing_else(chapter_tab_pdf):
    doc = DoclingDocument(name="b")
    doc.add_code("class circle : public shape { }; 9 INHERITANCE", prov=_to_tab(chapter_tab_pdf))
    doc.add_code("#define TITLE A", prov=_to_tab(chapter_tab_pdf))         # one tab letter is not the tab
    remove_chapter_tabs(doc, chapter_tab_pdf)
    assert _texts(doc) == ["class circle : public shape { };", "#define TITLE A"]


def test_a_separator_line_loses_the_tab_at_its_end(chapter_tab_pdf):
    """Book page 563: "//////// 11 FUNCTIONS". A line with no letters at all cannot be mixed up with the tab."""
    doc = DoclingDocument(name="b")
    doc.add_code("//////////////// 9 INHERITANCE", prov=_to_tab(chapter_tab_pdf))
    remove_chapter_tabs(doc, chapter_tab_pdf)
    assert _texts(doc) == ["////////////////"]


def test_the_tab_s_characters_are_found_for_the_code_lines(chapter_tab_pdf):
    """restore_code_lines() leaves them out of the page: the turned letters and the chapter's number."""
    import pypdfium2 as pdfium
    pdf = pdfium.PdfDocument(str(chapter_tab_pdf))
    try:
        found = []
        for index in range(len(pdf)):
            page = pdf[index]
            textpage = page.get_textpage()
            found.append("".join(sorted(textpage.get_text_range(i, 1) for i in tab_characters(page, textpage))))
            textpage.close()
            page.close()
    finally:
        pdf.close()
    assert found == ["".join(sorted("9INHERITANCE")), ""]


def test_a_paragraph_that_ends_with_the_tab_loses_it_and_only_it(chapter_tab_pdf):
    """Book page 887: the last keyword of a list, "this", came with the chapter tab glued on. A few capitals at the
    end of a sentence are not the tab, even when they are made of its letters."""
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "this 9 INHERITANCE", prov=_to_tab(chapter_tab_pdf))
    doc.add_text(DocItemLabel.TEXT, "Each node of a TREE", prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 1
    assert _texts(doc) == ["this", "Each node of a TREE"]


def test_a_paragraph_away_from_the_tab_keeps_the_tab_s_words_at_its_end(chapter_tab_pdf):
    """Only Docling's merging puts the tab at the end of a paragraph, and then the paragraph's box reaches it."""
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "this 9 INHERITANCE", prov=_prov(1))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0


def test_a_heading_in_capitals_keeps_its_words_like_the_tab_s(chapter_tab_pdf):
    """Some books print headings in capitals. In "MULTIPLE INHERITANCE" the tab's words cannot be told from the
    heading's own, so the heading stays whole."""
    doc = DoclingDocument(name="b")
    doc.add_heading("MULTIPLE INHERITANCE", level=2, prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0
    assert _texts(doc) == ["MULTIPLE INHERITANCE"]


def _cell(text: str, row: int, col: int, cols: int = 1, header: bool = False) -> TableCell:
    return TableCell(text=text, start_row_offset_idx=row, end_row_offset_idx=row + 1, start_col_offset_idx=col,
                     end_col_offset_idx=col + cols, col_span=cols, column_header=header)


def test_a_table_column_made_of_the_tab_is_removed(chapter_tab_pdf):
    """Book page 923: Docling read the tab beside TABLE F.1 as a fourth column."""
    cells = [_cell("Name", 0, 0, header=True), _cell("Arguments", 0, 1, header=True), _cell("", 0, 2, header=True),
             _cell("Mutating Sequence Operations", 1, 0, cols=3),
             _cell("count", 2, 0), _cell("first, last, value, n", 2, 1), _cell("9", 2, 2),
             _cell("count_if", 3, 0), _cell("first, last, predicate, n", 3, 1), _cell("INHERITANCE", 3, 2)]
    doc = DoclingDocument(name="b")
    doc.add_table(data=TableData(num_rows=4, num_cols=3, table_cells=cells), prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 1
    [table] = _texts(doc)
    assert "INHERITANCE" not in table and "| 9" not in table
    assert table.splitlines()[0].count("|") == 3                           # two columns are left
    assert "Mutating Sequence Operations" in table
    [section] = [c for c in doc.tables[0].data.table_cells if c.text == "Mutating Sequence Operations"]
    assert (section.start_col_offset_idx, section.end_col_offset_idx) == (0, 2)        # across what is left


def test_a_real_last_column_stays(chapter_tab_pdf):
    cells = [_cell("Name", 0, 0, header=True), _cell("Random Access", 0, 1, header=True),
             _cell("sort", 1, 0), _cell("X", 1, 1)]
    doc = DoclingDocument(name="b")
    doc.add_table(data=TableData(num_rows=2, num_cols=2, table_cells=cells), prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0


def _two_columns(*rows: tuple[str, str], prov: ProvenanceItem, last_header: str = "Arguments") -> DoclingDocument:
    cells = [_cell("Name", 0, 0, header=True), _cell(last_header, 0, 1, header=True)]
    for n, (name, last) in enumerate(rows, start=1):
        cells += [_cell(name, n, 0), _cell(last, n, 1)]
    doc = DoclingDocument(name="b")
    doc.add_table(data=TableData(num_rows=len(rows) + 1, num_cols=2, table_cells=cells), prov=prov)
    return doc


def _column(doc: DoclingDocument, col: int) -> list[str]:
    cells = sorted(doc.tables[0].data.table_cells, key=lambda c: c.start_row_offset_idx)
    return [c.text for c in cells if c.start_col_offset_idx == col and not c.column_header]


def test_the_tab_at_the_end_of_cells_in_the_last_column_is_taken_off(chapter_tab_pdf):
    """Book page 925 in ACCURATE mode: the tab's words went to the end of the Arguments cells, spread over rows
    ("first, n, gen F", "first, last, value STL AND"). The other columns are not the tab's neighbours."""
    doc = _two_columns(("generate_n INHERITANCE", "first, n, gen 9"), ("remove", "first, last, value INHERITANCE"),
                       prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 2
    assert _column(doc, 1) == ["first, n, gen", "first, last, value"]
    assert _column(doc, 0) == ["generate_n INHERITANCE", "remove"]


def test_a_few_capitals_at_the_end_of_a_cell_are_not_the_tab(chapter_tab_pdf):
    """ "TEN" is made of the tab's letters, but a quarter of them is not the tab."""
    doc = _two_columns(("fill_n", "first, last, TEN"), prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0
    assert _column(doc, 1) == ["first, last, TEN"]


def test_a_cell_made_only_of_capitals_is_never_cut(chapter_tab_pdf):
    """Like the Symbol column of an ASCII table: "C" is data. The column has a header, so it is no tab column."""
    doc = _two_columns(("67", "INHERITANCE"), ("57", "9"), last_header="Symbol", prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0
    assert _column(doc, 1) == ["INHERITANCE", "9"]


def test_with_a_tab_in_ordinary_letters_the_end_of_a_cell_stays(make_chapter_tab_pdf):
    """As with headings: only words in capitals are taken for the tab."""
    path = make_chapter_tab_pdf("Inheritance")
    doc = _two_columns(("sort", "first, last 9 Inheritance"), prov=_to_tab(path))
    assert remove_chapter_tabs(doc, path) == 0


def test_each_of_the_tab_s_letters_is_taken_from_the_cells_once(chapter_tab_pdf):
    doc = _two_columns(("sort", "first, last 9 INHERITANCE"), ("stable_sort", "first, last INHERITANCE"),
                       prov=_to_tab(chapter_tab_pdf))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 1
    assert _column(doc, 1) == ["first, last", "first, last INHERITANCE"]


def test_a_table_away_from_the_tab_keeps_its_cells(chapter_tab_pdf):
    doc = _two_columns(("generate_n", "first, n, gen 9"), ("remove", "first, last, value INHERITANCE"), prov=_prov(1))
    assert remove_chapter_tabs(doc, chapter_tab_pdf) == 0


def test_the_pdf_loader_leaves_the_tab_out(chapter_tab_pdf, monkeypatch, data_dir):
    def docling_with_the_tab(path, source_type, file_sha256=None):
        doc = DoclingDocument(name="chapter")
        doc.add_text(DocItemLabel.TEXT, "Inheritance lets a class reuse another class.", prov=_prov(1))
        doc.add_text(DocItemLabel.TEXT, "9 INHERITANCE", prov=_on_tab(chapter_tab_pdf))
        return Conversion(doc)

    monkeypatch.setattr(pdf, "convert", docling_with_the_tab)
    doc = ingest_file(chapter_tab_pdf, "r1", "c1")
    assert [b.text for b in doc.blocks] == ["Inheritance lets a class reuse another class."]
    assert {"chapter_tabs", "outlines", "page_lines"} <= set(doc.quality.seconds_taken)


# ======================================================================== contents and index pages

def _book_with_contents_and_index() -> DoclingDocument:
    """Ten pages: contents on page 1, course text on pages 2 to 8, the index on pages 9 and 10."""
    from docling_core.types.doc import Size, TableData
    doc = DoclingDocument(name="book")
    for page in range(1, 11):
        doc.add_page(page_no=page, size=Size(width=595, height=842))
    doc.add_heading("3 Loops and Decisions 75", prov=_prov(1))
    doc.add_table(data=TableData(num_rows=1, num_cols=1), label=DocItemLabel.DOCUMENT_INDEX, prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "A loop repeats its body.", prov=_prov(5))
    doc.add_heading("Index", prov=_prov(9))
    doc.add_table(data=TableData(num_rows=1, num_cols=1), label=DocItemLabel.DOCUMENT_INDEX, prov=_prov(9))
    doc.add_text(DocItemLabel.TEXT, "containers, 415-419 data hiding, 218", prov=_prov(10))
    return doc


def test_contents_and_index_pages_are_left_out_and_course_text_stays():
    """The OOP book: what Docling did not take for a document index on those pages still came through: "3 Loops
    and Decisions 75", index entries as paragraphs ("containers, 415-419 data hiding, 218")."""
    from app.ingestion.pdf_furniture import remove_contents_and_index
    doc = _book_with_contents_and_index()
    assert remove_contents_and_index(doc) == 5
    assert _texts(doc) == ["A loop repeats its body."]


def test_an_index_heading_early_in_the_book_is_course_text():
    """Only the index at the end of the book is left out: a database book has a chapter about indexes."""
    from app.ingestion.pdf_furniture import remove_contents_and_index
    doc = _book_with_contents_and_index()
    doc.texts[2].prov[0].page_no = 3                     # "Index" on page 3 of 10
    remove_contents_and_index(doc)
    assert "Index" in _texts(doc)


def test_the_first_and_last_contents_pages_go_when_docling_read_them_as_lists():
    """DataStructures.pdf: Docling found the document index on contents pages 9 to 14 only. Page 8 (its heading set
    letter-spaced, "CO NTE NTS", and the first entries) and page 15 (the last entries) came through: 36 entries,
    one chunk cited as pages 8-15. A page beside the contents whose lines end in page numbers goes too; the preface
    after it stays."""
    from docling_core.types.doc import Size, TableData
    from app.ingestion.pdf_furniture import remove_contents_and_index
    doc = DoclingDocument(name="book")
    for page in range(1, 11):
        doc.add_page(page_no=page, size=Size(width=595, height=842))
    doc.add_heading("CO NTE NTS", prov=_prov(1))
    for entry in ["Preface xv", "1.1 What's This Book About? 1", "1.2 Mathematics Review 2"]:
        doc.add_text(DocItemLabel.TEXT, entry, prov=_prov(1))
    doc.add_table(data=TableData(num_rows=1, num_cols=1), label=DocItemLabel.DOCUMENT_INDEX, prov=_prov(2))
    for entry in ["12.4 Suffix Arrays and Suffix Trees 579", "Summary 606", "Exercises 608"]:
        doc.add_text(DocItemLabel.TEXT, entry, prov=_prov(3))
    doc.add_heading("Preface", prov=_prov(4))
    doc.add_text(DocItemLabel.TEXT, "This book describes data structures, methods of organizing data.", prov=_prov(4))
    doc.add_text(DocItemLabel.TEXT, "The second edition was published in 1999.", prov=_prov(4))
    remove_contents_and_index(doc)
    assert _texts(doc) == ["Preface", "This book describes data structures, methods of organizing data.",
                           "The second edition was published in 1999."]


def test_a_roman_running_head_read_as_a_heading_is_left_out():
    """DataStructures.pdf page 19: "xviii Preface", the running head at the top of the page, was a heading. The same
    words lower on a page, and a real heading at the top, stay."""
    from docling_core.types.doc import Size
    doc = DoclingDocument(name="book")
    doc.add_page(page_no=1, size=Size(width=595, height=842))
    top = BoundingBox(l=72, t=50, r=300, b=62, coord_origin=CoordOrigin.TOPLEFT)
    lower = BoundingBox(l=72, t=400, r=300, b=412, coord_origin=CoordOrigin.TOPLEFT)
    doc.add_heading("xviii Preface", prov=_prov(1, top))
    doc.add_heading("Appendix C", prov=_prov(1, top))
    doc.add_text(DocItemLabel.TEXT, "This book is far too brief to be used in such a course.", prov=_prov(1, lower))
    doc.add_heading("xviii Preface", prov=_prov(1, lower))
    assert remove_running_heads(doc) == 1
    assert _texts(doc) == ["Appendix C", "This book is far too brief to be used in such a course.", "xviii Preface"]


def test_a_book_without_a_document_index_is_left_as_it_is():
    from app.ingestion.pdf_furniture import remove_contents_and_index
    doc = DoclingDocument(name="b")
    doc.add_text(DocItemLabel.TEXT, "A loop repeats its body.", prov=_prov(1))
    assert remove_contents_and_index(doc) == 0



# ======================================================================== a chapter's outline

_SECTIONS = ("Why Do We Need OOP?", "C++ and C", "Laying the Groundwork")


def _chapter(entries: list[str], sections: tuple[str, ...] = _SECTIONS, headed: int = 0) -> DoclingDocument:
    """A chapter's first page as name_chapters() leaves the OOP book's: the chapter's heading, "IN THIS CHAPTER",
    the outline (its first `headed` entries read as headings), the printed label made the chapter's heading again.
    Page 2: the chapter's text and its sections. Page 3: the next chapter."""
    from docling_core.types.doc import Size
    doc = DoclingDocument(name="book")
    for page in range(1, 4):
        doc.add_page(page_no=page, size=Size(width=595, height=842))
    doc.add_heading("Chapter 1: The Big Picture", level=1, prov=_prov(1))
    doc.add_heading("IN THIS CHAPTER", level=2, prov=_prov(1))
    for entry in entries[:headed]:
        doc.add_heading(entry, level=2, prov=_prov(1))
    group = doc.add_list_group()
    for entry in entries[headed:]:
        doc.add_list_item(entry, parent=group, prov=_prov(1))
    doc.add_heading("Chapter 1: The Big Picture", level=1, prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "This book teaches you how to program in C++.", prov=_prov(2))
    for section in sections:
        doc.add_heading(section, level=2, prov=_prov(2))
        doc.add_text(DocItemLabel.TEXT, f"About {section}", prov=_prov(2))
    doc.add_heading("Chapter 2: C++ Programming Basics", level=1, prov=_prov(3))
    doc.add_heading("C++ and C", level=2, prov=_prov(3))
    return doc


def _paths(doc: DoclingDocument) -> list[tuple[str, list[str]]]:
    return [(b.text, b.heading_path[1:]) for b in to_blocks(doc, "pdf", "OOP book")]


def test_a_chapter_s_outline_goes_with_its_heading_and_the_chapter_s_heading_printed_again():
    """The OOP book: 22 chapters open with "IN THIS CHAPTER" and entries ending in printed page numbers (its page
    162 is PDF page 187); each outline was a chunk of its own, and each chapter's heading came twice."""
    doc = _chapter(["Why Do We Need OOP? 10", "C++ and C 22", "Laying the Groundwork 23"])
    assert remove_chapter_outlines(doc) == 5
    assert _paths(doc)[:3] == [("Chapter 1: The Big Picture", ["Chapter 1: The Big Picture"]),
                               ("This book teaches you how to program in C++.", ["Chapter 1: The Big Picture"]),
                               ("Why Do We Need OOP?", ["Chapter 1: The Big Picture", "Why Do We Need OOP?"])]
    assert ("Chapter 2: C++ Programming Basics", ["Chapter 2: C++ Programming Basics"]) in _paths(doc)


def test_an_outline_of_two_entries_goes_when_docling_read_one_as_a_heading():
    """The OOP book's chapter 4: "Structures 132" a heading, "Enumerations 148" a list item."""
    doc = _chapter(["Structures 132", "Enumerations 148"], sections=("Structures", "Enumerations"), headed=1)
    assert remove_chapter_outlines(doc) == 4
    assert _paths(doc)[:2] == [("Chapter 1: The Big Picture", ["Chapter 1: The Big Picture"]),
                               ("This book teaches you how to program in C++.", ["Chapter 1: The Big Picture"])]


def test_a_list_ending_in_numbers_that_names_none_of_the_chapter_s_sections_stays():
    doc = _chapter(["Press key 1", "Press key 2", "Press key 3"])
    assert remove_chapter_outlines(doc) == 0
    assert ("- Press key 2", ["Chapter 1: The Big Picture", "IN THIS CHAPTER"]) in _paths(doc)


def test_entries_whose_numbers_go_down_or_that_stand_alone_are_no_outline():
    assert remove_chapter_outlines(_chapter(["C++ and C 22", "Why Do We Need OOP? 10"])) == 0
    assert remove_chapter_outlines(_chapter(["C++ and C 22"])) == 0


def test_entries_away_from_a_chapter_s_first_page_stay():
    """A review list in the chapter's text that names its sections with their pages is the chapter's text."""
    from docling_core.types.doc import Size
    doc = DoclingDocument(name="book")
    for page in range(1, 4):
        doc.add_page(page_no=page, size=Size(width=595, height=842))
    doc.add_heading("Chapter 1: The Big Picture", level=1, prov=_prov(1))
    doc.add_text(DocItemLabel.TEXT, "This book teaches you how to program in C++.", prov=_prov(1))
    doc.add_heading("Review", level=2, prov=_prov(2))
    group = doc.add_list_group()
    for entry in ["C++ and C 22", "Laying the Groundwork 23"]:
        doc.add_list_item(entry, parent=group, prov=_prov(2))
    for section in _SECTIONS:
        doc.add_heading(section, level=2, prov=_prov(3))
    assert remove_chapter_outlines(doc) == 0


# ======================================================================== lines printed on most pages

def _footer_pdf(tmp_path, pages=4, footer_on=None):
    """A book whose pages print a footer in two pieces, as PF1.pdf does: "©2015 Book Author" at the left and the
    draft's date at the right, 50 points over the bottom edge. `footer_on`: the pages that print it (all by default)."""
    content = []
    for n in range(1, pages + 1):
        text = f"BT /F1 11 Tf 72 700 Td (Body text of page {n}.) Tj ET"
        if footer_on is None or n in footer_on:
            text += (f" BT /F1 8 Tf 72 50 Td (©2015 Book Author) Tj ET"
                     f" BT /F1 8 Tf 420 50 Td (Draft date: May {n}, 2015) Tj ET")
        content.append(text)
    return write_pdf(tmp_path / "book.pdf", content, fonts=("Times-Roman",))


def _book(pages: int) -> DoclingDocument:
    from docling_core.types.doc import Size
    doc = DoclingDocument(name="book")
    for n in range(1, pages + 1):
        doc.add_page(page_no=n, size=Size(width=595, height=842))
    return doc


_TO_FOOTER = BoundingBox(l=72, t=130, r=530, b=796, coord_origin=CoordOrigin.TOPLEFT)    # the column down to the footer
_FOOTER = BoundingBox(l=72, t=780, r=530, b=796, coord_origin=CoordOrigin.TOPLEFT)


def test_the_footer_most_pages_print_is_found_with_where_it_stands(tmp_path):
    lines = page_lines(_footer_pdf(tmp_path))
    assert sorted(lines) == [1, 2, 3, 4]
    assert [line.text for line in lines[2]] == ["©2015 Book Author", "Draft date: May 2, 2015"]
    assert all(770 < line.top < line.bottom < 800 for line in lines[2])      # from the top edge, as Docling measures


def test_a_line_on_few_pages_is_no_footer(tmp_path):
    assert page_lines(_footer_pdf(tmp_path, footer_on={2})) == {}


def test_the_footer_goes_from_the_text_and_the_words_elsewhere_stay(tmp_path):
    """PF1.pdf: the footer as a paragraph of its own, in either order (pages 65, 424), joined to the sentence above it
    (page 624: "on most systems prints ©2015 Richard L. Halterman"), and its words in a sentence away from it."""
    doc = _book(4)
    doc.add_text(DocItemLabel.TEXT, "Body text of page 1. ©2015 Book Author", prov=_prov(1, _TO_FOOTER))
    doc.add_text(DocItemLabel.TEXT, "©2015 Book Author Draft date: May 2, 2015", prov=_prov(2, _FOOTER))
    doc.add_text(DocItemLabel.TEXT, "Draft date: May 3, 2015 © 2015 Book Author", prov=_prov(3, _FOOTER))
    doc.add_text(DocItemLabel.TEXT, "We thank ©2015 Book Author", prov=_prov(4))                  # high on the page
    doc.add_text(DocItemLabel.TEXT, "A ©2015 Book Author B", prov=_prov(4, _TO_FOOTER))          # not at an end
    blocks = remove_page_lines(to_blocks(doc, "pdf", "Book"), doc, _footer_pdf(tmp_path))
    assert [b.text for b in blocks] == ["Body text of page 1.", "We thank ©2015 Book Author", "A ©2015 Book Author B"]
    assert [b.seq for b in blocks] == [0, 1, 2]


def test_a_listing_keeps_its_indentation_when_the_footer_goes(tmp_path):
    doc = _book(4)
    doc.add_code("    total += n;\n}\n©2015 Book Author", prov=_prov(1, _TO_FOOTER))
    blocks = remove_page_lines(to_blocks(doc, "pdf", "Book"), doc, _footer_pdf(tmp_path))
    assert [b.text for b in blocks] == ["    total += n;\n}"]


def test_a_block_made_of_two_items_loses_the_footer_one_of_them_reaches(tmp_path):
    """restore_code_lines() joins a run Docling cut into items (PF1.pdf page 327); the block keeps the first one's id,
    whose box is higher on the page."""
    doc = _book(4)
    first = doc.add_text(DocItemLabel.TEXT, "you can invoke it", prov=_prov(1))
    second = doc.add_text(DocItemLabel.TEXT, "©2015 Book Author", prov=_prov(1, _FOOTER))
    block = to_blocks(doc, "pdf", "Book")[0]
    block = block.model_copy(update={"text": "©2015 Book Author",
                                     "extra": {**block.extra, "merged_from": [first.self_ref, second.self_ref]}})
    assert remove_page_lines([block], doc, _footer_pdf(tmp_path)) == []


def test_a_title_like_the_running_head_but_bigger_stays(tmp_path):
    """A guide's first page shows its title in big letters where the other pages print it small as a running head."""
    pages = ["BT /F1 8 Tf 72 805 Td (Figures pipeline guide) Tj ET"] * 3
    pages[0] += " BT /F1 24 Tf 72 760 Td (Figures pipeline guide) Tj ET"
    lines = page_lines(write_pdf(tmp_path / "guide.pdf", pages, fonts=("Times-Roman",)))
    assert [len(lines[n]) for n in (1, 2, 3)] == [1, 1, 1] and lines[1][0].bottom - lines[1][0].top < 12
