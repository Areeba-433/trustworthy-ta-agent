"""chunk_sections(), split_to_fit(), merge_locations() and finish(), on hand-made blocks.

No Docling and no tokenizer: `words` counts one token per word, so every size in these tests is easy to read.
"""
from typing import Any

import pytest
from pydantic import ValidationError

from app.ingestion.chunking.base import Draft, finish, merge_locations
from app.ingestion.chunking.sections import by_slide, chunk_sections
from app.ingestion.chunking.split import split_to_fit
from app.ingestion.contract import (MAX_CHUNK_TOKENS, Block, Location, ParsedDocument, QualityReport, SourceType,
                                    Status)

T = "DSA notes"


def words(text: str) -> int:
    return len(text.split())


def _text(n: int, word: str = "node") -> str:
    return " ".join([word] * n)


def _doc(*specs: dict[str, Any], source_type: SourceType = "pdf", status: Status = "ok") -> ParsedDocument:
    """Blocks from short specs: kind, text, path (after the title) and page; seq is filled in."""
    blocks = [Block(seq=i, kind=s.get("kind", "paragraph"), text=s["text"], heading_path=[T, *s.get("path", [])],
                    loc=Location(**s.get("loc", {"page": 1})), figure_id=s.get("figure_id"))
              for i, s in enumerate(specs)]
    return ParsedDocument(resource_id="r1", course_id="c1", file_name="notes.pdf", file_sha256="0" * 64,
                          source_type=source_type, title=T, parser="test", parser_version="1",
                          blocks=[] if status == "failed" else blocks,
                          quality=QualityReport(status=status, warnings=["w"] if status == "failed" else [],
                                                units_total=1, chars_total=1))


def _chunk(doc: ParsedDocument, **options: Any) -> list[Draft]:
    return chunk_sections(doc, count=words, **options)


# ================================================================ sections and packing

def test_a_file_of_headings_only_gets_one_chunk_of_its_headings():
    """An outline: headings add no text, so it got no chunk and its upload failed. Its headings are its content,
    one per line, under the file's title (the rule the DOCX chunker had on its own, now for every format)."""
    drafts = _chunk(_doc({"kind": "heading", "text": "Week 1: Arrays", "path": ["Week 1: Arrays"]},
                         {"kind": "heading", "text": "Week 2: Lists", "path": ["Week 2: Lists"], "loc": {"page": 2}}))
    assert [(d.text, d.heading_path, d.kinds, d.block_seqs) for d in drafts] == [
        ("Week 1: Arrays\nWeek 2: Lists", [T], ["heading"], [0, 1])]
    assert (drafts[0].loc.page, drafts[0].loc.page_end) == (1, 2)


def test_a_file_with_text_besides_its_headings_is_chunked_as_before():
    drafts = _chunk(_doc({"kind": "heading", "text": "Lists", "path": ["Lists"]}, {"text": "A list.", "path": ["Lists"]}))
    assert [(d.text, d.heading_path) for d in drafts] == [("A list.", [T, "Lists"])]


def test_small_blocks_of_one_section_share_a_chunk_and_headings_add_no_text():
    drafts = _chunk(_doc(
        {"kind": "heading", "text": "Lists", "path": ["Lists"]},
        {"text": "A list keeps values in order.", "path": ["Lists"]},
        {"text": "Each value sits in a node.", "path": ["Lists"]},
    ))
    assert len(drafts) == 1
    assert drafts[0].text == "A list keeps values in order.\n\nEach value sits in a node."
    assert (drafts[0].heading_path, drafts[0].kinds, drafts[0].block_seqs) == ([T, "Lists"], ["paragraph"], [1, 2])


def test_a_new_section_always_starts_a_new_chunk():
    drafts = _chunk(_doc(
        {"kind": "heading", "text": "Stacks", "path": ["Stacks"]},
        {"text": "Last in, first out.", "path": ["Stacks"]},
        {"kind": "heading", "text": "Queues", "path": ["Queues"]},
        {"text": "First in, first out.", "path": ["Queues"]},
    ))
    assert [(d.heading_path[-1], d.text) for d in drafts] == [("Stacks", "Last in, first out."),
                                                              ("Queues", "First in, first out.")]


def test_two_sections_with_the_same_heading_stay_apart():
    drafts = _chunk(_doc(
        {"kind": "heading", "text": "Example", "path": ["Lists", "Example"]},
        {"text": "Insert 3 at the head.", "path": ["Lists", "Example"]},
        {"kind": "heading", "text": "Example", "path": ["Lists", "Example"]},
        {"text": "Delete the last node.", "path": ["Lists", "Example"]},
    ))
    assert [d.text for d in drafts] == ["Insert 3 at the head.", "Delete the last node."]


def test_a_section_with_only_headings_makes_no_chunk():
    drafts = _chunk(_doc(
        {"kind": "heading", "text": "Lists", "path": ["Lists"]},
        {"kind": "heading", "text": "Arrays", "path": ["Lists", "Arrays"]},
        {"text": "An array stores values side by side.", "path": ["Lists", "Arrays"]},
    ))
    assert [(d.heading_path, d.text) for d in drafts] == [
        ([T, "Lists", "Arrays"], "An array stores values side by side."),
    ]


def test_blocks_are_packed_up_to_the_target_and_a_block_that_does_not_fit_starts_the_next_chunk():
    drafts = _chunk(_doc(*[{"text": _text(100), "path": ["Lists"]} for _ in range(5)]))
    assert [d.block_seqs for d in drafts] == [[0, 1, 2], [3, 4]]
    assert all(words(d.text) <= 384 for d in drafts)


def test_a_block_between_the_target_and_the_limit_stays_whole():
    drafts = _chunk(_doc({"text": _text(450), "path": ["Lists"]}))
    assert [words(d.text) for d in drafts] == [450]


def test_a_small_last_chunk_joins_the_one_before_it_when_both_fit():
    joined = _chunk(_doc({"text": _text(400), "path": ["Lists"]}, {"text": _text(20), "path": ["Lists"]}))
    apart = _chunk(_doc({"text": _text(500), "path": ["Lists"]}, {"text": _text(20), "path": ["Lists"]}))
    assert [d.block_seqs for d in joined] == [[0, 1]]
    assert [d.block_seqs for d in apart] == [[0], [1]]              # 520 would pass the limit


# ================================================================ join_intros: books

def test_a_short_introduction_joins_its_first_subsection_under_the_subsection_s_path():
    doc = _doc(
        {"kind": "heading", "text": "Inheritance", "path": ["Inheritance"]},
        {"text": "This chapter shows how classes inherit.", "path": ["Inheritance"]},
        {"kind": "heading", "text": "Base Class", "path": ["Inheritance", "Base Class"]},
        {"text": _text(100), "path": ["Inheritance", "Base Class"]},
    )
    joined = _chunk(doc, join_intros=True)
    assert [(d.block_seqs, d.heading_path) for d in joined] == [([1, 3], [T, "Inheritance", "Base Class"])]
    assert joined[0].text.startswith("This chapter shows how classes inherit.\n\nnode node")
    assert [d.block_seqs for d in _chunk(doc)] == [[1], [3]]          # off by default: other formats keep apart


def test_short_introductions_join_down_through_their_subsections():
    drafts = _chunk(_doc(
        {"text": "About the chapter.", "path": ["Inheritance"]},
        {"text": "About the section.", "path": ["Inheritance", "Base Class"]},
        {"text": _text(100), "path": ["Inheritance", "Base Class", "Access"]},
    ), join_intros=True)
    assert [(d.block_seqs, d.heading_path) for d in drafts] == [([0, 1, 2], [T, "Inheritance", "Base Class", "Access"])]


def test_a_short_section_is_not_joined_to_the_next_section_when_that_is_no_subsection_of_it():
    drafts = _chunk(_doc(
        {"text": "A short section.", "path": ["Inheritance", "Base Class"]},
        {"text": _text(100), "path": ["Inheritance", "Derived Class"]},       # a sibling
        {"text": "Another short one.", "path": ["Inheritance", "Summary"]},   # the last section
    ), join_intros=True)
    assert [d.block_seqs for d in drafts] == [[0], [1], [2]]


def test_a_section_of_the_minimum_size_or_more_stays_apart_from_its_subsection():
    drafts = _chunk(_doc(
        {"text": _text(64), "path": ["Inheritance"]},
        {"text": _text(100), "path": ["Inheritance", "Base Class"]},
    ), join_intros=True)
    assert [d.block_seqs for d in drafts] == [[0], [1]]


def test_a_short_lead_joins_the_next_chunk_of_its_section_when_both_fit():
    """"Here's the listing:" and the listing that did not fit next to it under the target."""
    drafts = _chunk(_doc(
        {"text": "Here's the listing:", "path": ["Arrays"]},
        {"kind": "code", "text": _text(450), "path": ["Arrays"]},
        {"text": "Not even a sentence.", "path": ["Arrays"]},
        {"kind": "code", "text": _text(510), "path": ["Arrays"]},
    ), join_intros=True)
    assert [d.block_seqs for d in drafts] == [[0, 1], [2], [3]]       # 4 + 510 words would pass the limit
    assert [d.kinds for d in drafts][0] == ["paragraph", "code"]
    assert [d.block_seqs for d in _chunk(_doc(
        {"text": "Here's the listing:", "path": ["Arrays"]},
        {"kind": "code", "text": _text(450), "path": ["Arrays"]}))] == [[0], [1]]


def test_the_pdf_chunker_joins_introductions(word_tokens):
    from app.ingestion.chunking.chunkers import pdf
    chunked = pdf.chunk(_doc({"text": "About the chapter.", "path": ["Inheritance"]},
                             {"text": _text(100), "path": ["Inheritance", "Base Class"]}))
    assert chunked.chunker == "pdf-sections/4"
    assert [(c.block_seqs, c.heading_path) for c in chunked.chunks] == [([0, 1], [T, "Inheritance", "Base Class"])]


def test_a_chunk_covers_the_pages_of_all_its_blocks():
    drafts = _chunk(_doc(
        {"text": "Starts here.", "path": ["Lists"], "loc": {"page": 4}},
        {"text": "Runs on.", "path": ["Lists"], "loc": {"page": 4, "page_end": 5}},
        {"text": "Ends here.", "path": ["Lists"], "loc": {"page": 5}},
    ))
    assert (drafts[0].loc.page, drafts[0].loc.page_end) == (4, 5)


def test_slides_can_be_the_sections():
    drafts = _chunk(_doc(
        {"kind": "heading", "text": "Stacks", "path": ["Stacks"], "loc": {"slide": 1}},
        {"kind": "list_item", "text": "- push", "path": ["Stacks"], "loc": {"slide": 1}},
        {"kind": "slide_notes", "text": "Mention the call stack.", "path": ["Stacks"], "loc": {"slide": 1}},
        {"kind": "list_item", "text": "- pop", "path": ["Stacks"], "loc": {"slide": 2}},
        source_type="pptx"), section_key=by_slide)
    assert [(d.loc.slide, d.kinds) for d in drafts] == [(1, ["list_item", "slide_notes"]), (2, ["list_item"])]


def test_a_failed_document_is_never_chunked():
    with pytest.raises(ValueError):
        _chunk(_doc({"text": "x"}, status="failed"))


# ================================================================ cutting a block that is too long

def test_a_long_paragraph_is_cut_between_sentences():
    sentences = [f"Sentence {i} explains one more step of the insertion." for i in range(70)]   # 630 words
    drafts = _chunk(_doc({"text": " ".join(sentences), "path": ["Lists"]}))
    assert len(drafts) > 1 and all(words(d.text) <= 384 for d in drafts)
    assert all(d.text.endswith(".") for d in drafts)               # no sentence was cut
    assert " ".join(d.text for d in drafts) == " ".join(sentences)  # nothing lost, nothing repeated
    assert all(d.block_seqs == [0] for d in drafts)


def test_a_long_code_block_is_cut_between_lines_and_keeps_its_indentation():
    lines = [f"    total = total + values[{i}] * weight;" for i in range(120)]                # 720 words
    drafts = _chunk(_doc({"kind": "code", "text": "\n".join(lines), "path": ["Loops"]}))
    assert len(drafts) > 1
    assert all(line in lines for d in drafts for line in d.text.split("\n"))
    assert "\n".join(d.text for d in drafts) == "\n".join(lines)


def test_a_long_table_is_cut_between_rows_and_every_piece_keeps_the_header():
    header = ["| Operation | Cost |", "|---|---|"]
    rows = [f"| insert value {i} at the head of the list | O(1) |" for i in range(80)]         # 960 words
    drafts = _chunk(_doc({"kind": "table", "text": "\n".join(header + rows), "path": ["Costs"]}))
    assert len(drafts) > 1
    assert all(d.text.split("\n")[:2] == header for d in drafts)
    assert [row for d in drafts for row in d.text.split("\n")[2:]] == rows


def test_a_long_table_with_its_caption_on_top_keeps_caption_and_header_in_every_piece():
    header = ["TABLE F.1 Algorithms", "", "| Operation | Cost |", "|---|---|"]
    rows = [f"| insert value {i} at the head of the list | O(1) |" for i in range(80)]
    drafts = _chunk(_doc({"kind": "table", "text": "\n".join(header + rows), "path": ["Costs"]}))
    assert len(drafts) > 1
    assert all(d.text.split("\n")[:4] == header for d in drafts)
    assert [row for d in drafts for row in d.text.split("\n")[4:]] == rows


def test_one_word_longer_than_the_limit_is_cut_by_characters():
    pieces = split_to_fit("x" * 1000, "paragraph", 300, len)        # here a "token" is one character
    assert all(len(p) <= 300 for p in pieces) and "".join(pieces) == "x" * 1000


# ================================================================ locations and finish()

def test_merged_locations_take_the_first_start_and_the_last_end():
    lines = merge_locations([Location(line_start=3, line_end=5), Location(line_start=6, line_end=9)])
    times = merge_locations([Location(t_start=0.0, t_end=60.0), Location(t_start=60.0, t_end=125.5)])
    pages = merge_locations([Location(page=7), Location(page=7)])
    assert (lines.line_start, lines.line_end) == (3, 9)
    assert (times.t_start, times.t_end) == (0.0, 125.5)              # 0.0 is a real start, not "missing"
    assert (pages.page, pages.page_end) == (7, None)                 # one page: no range


def test_finish_numbers_the_chunks_and_counts_their_tokens():
    doc = _doc({"text": "x", "path": ["Lists"]})
    drafts = [Draft(text="A node holds a value.", heading_path=[T, "Lists"], loc=Location(page=1),
                    kinds=["paragraph"], block_seqs=[0]),
              Draft(text="The head is the first node.", heading_path=[T, "Lists"], loc=Location(page=2),
                    kinds=["paragraph"], block_seqs=[0])]
    chunked = finish(doc, drafts, "test/1", count=words)
    assert [(c.seq, c.chunk_id, c.token_count) for c in chunked.chunks] == [(0, "r1:0", 5), (1, "r1:1", 6)]
    assert (chunked.course_id, chunked.chunker) == ("c1", "test/1")


def test_finish_refuses_a_chunk_over_the_limit():
    doc = _doc({"text": "x", "path": ["Lists"]})
    too_long = Draft(text=_text(MAX_CHUNK_TOKENS + 1), heading_path=[T, "Lists"], loc=Location(page=1),
                     kinds=["paragraph"], block_seqs=[0])
    with pytest.raises(ValidationError):
        finish(doc, [too_long], "test/1", count=words)


# ================================================================ figures (contract 2.1)

def test_a_chunk_lists_the_figures_of_its_blocks_in_order_without_repeats():
    doc = _doc({"text": _text(5)}, {"kind": "caption", "text": "FIGURE 1.1 A list", "figure_id": "fig4"},
               {"kind": "figure_text", "text": "head", "figure_id": "fig4"},
               {"kind": "figure", "text": "[Figure]", "figure_id": "fig2"})
    assert [d.figure_ids for d in _chunk(doc)] == [["fig4", "fig2"]]


def test_a_figure_whose_words_fall_into_two_chunks_is_linked_from_both():
    doc = _doc({"kind": "figure_text", "text": _text(30, "head"), "figure_id": "fig1"},
               {"kind": "caption", "text": _text(30, "list"), "figure_id": "fig1"})
    assert [d.figure_ids for d in _chunk(doc, target=40, minimum=1)] == [["fig1"], ["fig1"]]


def test_a_small_last_chunk_brings_its_figures_when_it_joins():
    doc = _doc({"text": _text(30)}, {"kind": "caption", "text": "FIGURE 2.1 Push", "figure_id": "fig9"})
    drafts = _chunk(doc, target=31, minimum=10)
    assert len(drafts) == 1 and drafts[0].figure_ids == ["fig9"]


def test_finish_names_each_figure_with_the_resource_id():
    doc = _doc({"kind": "figure", "text": "[Figure]", "figure_id": "fig3"})
    assert finish(doc, _chunk(doc), "test/1", count=words).chunks[0].figure_ids == ["r1:fig3"]


# ================================================================ share_figures: a figure and the text under it (PDF)

def _screenshot_then_text(**pages: int) -> ParsedDocument:
    """A paragraph, a screenshot at the end of its chunk, and the long paragraph under it that explains it (the
    Binary Analysis assignment, page 12): 300 + [Figure] fits a chunk of 384, the 200 words after it do not."""
    return _doc({"text": _text(300), "path": ["Task 2"], "loc": {"page": pages.get("before", 12)}},
                {"kind": "figure", "text": "[Figure]", "path": ["Task 2"], "figure_id": "fig14",
                 "loc": {"page": pages.get("figure", 12)}},
                {"text": "This screenshot demonstrates " + _text(197), "path": ["Task 2"],
                 "loc": {"page": pages.get("after", 12)}})


def test_a_figure_that_ends_a_chunk_also_starts_the_next_chunk_on_its_page():
    drafts = _chunk(_screenshot_then_text(), share_figures=True)
    assert [(d.block_seqs, d.figure_ids) for d in drafts] == [([0, 1], ["fig14"]), ([1, 2], ["fig14"])]
    assert drafts[1].text.startswith("[Figure]\n\nThis screenshot demonstrates")
    assert drafts[1].kinds == ["figure", "paragraph"] and drafts[1].loc.page == 12


def test_without_share_figures_a_figure_stays_in_one_chunk():
    assert [d.block_seqs for d in _chunk(_screenshot_then_text())] == [[0, 1], [2]]


def test_a_figure_is_not_shared_with_a_chunk_that_starts_on_another_page():
    """Binary Analysis page 5: the screenshot under "I disassembled ..." belongs above; the next chunk is page 6."""
    drafts = _chunk(_screenshot_then_text(before=5, figure=5, after=6), share_figures=True)
    assert [d.block_seqs for d in drafts] == [[0, 1], [2]]


def test_a_figure_is_not_shared_when_the_next_chunk_would_pass_the_limit():
    doc = _doc({"text": _text(300)}, {"kind": "figure", "text": "[Figure]", "figure_id": "fig1"},
               {"text": _text(512)})
    assert [d.block_seqs for d in _chunk(doc, share_figures=True)] == [[0, 1], [2]]   # 1 + 512 would pass 512


def test_a_figure_is_never_shared_with_the_next_section():
    doc = _doc({"text": _text(300), "path": ["Task 1"]},
               {"kind": "figure", "text": "[Figure]", "path": ["Task 1"], "figure_id": "fig3"},
               {"kind": "heading", "text": "Task 2", "path": ["Task 2"]},
               {"text": _text(50), "path": ["Task 2"]})
    assert [d.block_seqs for d in _chunk(doc, share_figures=True)] == [[0, 1], [3]]


def test_a_book_figure_is_shared_with_its_words_and_caption():
    """A book page: a FIGURE caption ends a chunk; the text under the figure starts the next."""
    doc = _doc({"text": _text(300)},
               {"kind": "figure_text", "text": "int float double", "figure_id": "fig17"},
               {"kind": "caption", "text": "FIGURE 2.6 Types in memory.", "figure_id": "fig17"},
               {"text": "Each type takes a different amount of memory " + _text(150)})
    drafts = _chunk(doc, share_figures=True)
    assert [d.block_seqs for d in drafts] == [[0, 1, 2], [1, 2, 3]]
    assert drafts[1].text.startswith("int float double\n\nFIGURE 2.6 Types in memory.\n\nEach type takes")


def test_a_chunk_that_is_only_a_figure_is_not_copied_into_the_next_chunk():
    """A slide whose picture holds seven rows of numbers: they inside a picture fill a chunk of their own; the table after them is
    on the same page. That chunk already is the figure's: copying it would only repeat the rows."""
    doc = _doc({"kind": "figure_text", "text": _text(70, "37"), "figure_id": "fig6", "loc": {"page": 39}},
               {"kind": "table", "text": _text(340, "|"), "loc": {"page": 39}})
    assert [d.block_seqs for d in _chunk(doc, share_figures=True)] == [[0], [1]]


def test_a_figure_whose_words_go_on_in_the_next_chunk_is_not_shared_again():
    doc = _doc({"kind": "figure_text", "text": _text(30, "head"), "figure_id": "fig1"},
               {"kind": "caption", "text": _text(30, "list"), "figure_id": "fig1"})
    assert [d.block_seqs for d in _chunk(doc, target=40, minimum=1, share_figures=True)] == [[0], [1]]


# ================================================================ name_pieces: which listing a piece is from (PDF)

def _listing(first_line: str, lines: int = 120) -> str:
    return "\n".join([first_line] + [f"   total = total + values[{i}] * weight;" for i in range(lines)])


def test_later_pieces_of_a_cut_listing_say_which_listing_they_are():
    """A piece from the middle of a long listing began with a plain statement and named no program."""
    listing = _listing("// shapes.cpp")
    drafts = _chunk(_doc({"kind": "code", "text": listing, "path": ["Shapes"]}), name_pieces=True)
    assert len(drafts) > 1 and drafts[0].text.startswith("// shapes.cpp\n")
    assert all(d.text.startswith("// shapes.cpp (continued)\n") for d in drafts[1:])
    assert all(words(d.text) <= 384 + 4 for d in drafts)
    pieces = [drafts[0].text] + [d.text.split("\n", 1)[1] for d in drafts[1:]]
    assert "\n".join(pieces) == listing                            # the listing itself is unchanged


@pytest.mark.parametrize("first, label", [("# plot.py", "# plot.py (continued)"),
                                          ("/* sort.c */", "/* sort.c (continued) */"),
                                          ("-- report.sql", "-- report.sql (continued)")])
def test_the_line_keeps_the_listing_s_own_comment_style(first, label):
    drafts = _chunk(_doc({"kind": "code", "text": _listing(first)}), name_pieces=True)
    assert drafts[1].text.split("\n", 1)[0] == label


def test_a_cut_listing_whose_first_line_names_no_file_gets_no_line():
    drafts = _chunk(_doc({"kind": "code", "text": _listing("int main()")}), name_pieces=True)
    assert len(drafts) > 1 and not any("(continued)" in d.text for d in drafts)


def test_only_code_gets_the_line_and_only_when_asked():
    paragraph = " ".join(f"// see file{i}.cpp for step {i} of the insertion." for i in range(70))
    assert not any("(continued)" in d.text for d in _chunk(_doc({"text": paragraph}), name_pieces=True))
    assert not any("(continued)" in d.text for d in _chunk(_doc({"kind": "code", "text": _listing("// a.cpp")})))


def test_the_pdf_chunker_shares_figures_and_names_pieces(word_tokens):
    from app.ingestion.chunking.chunkers import pdf
    chunked = pdf.chunk(_screenshot_then_text())
    assert [c.figure_ids for c in chunked.chunks] == [["r1:fig14"], ["r1:fig14"]]
    chunked = pdf.chunk(_doc({"kind": "code", "text": _listing("// shapes.cpp")}))
    assert chunked.chunks[1].text.startswith("// shapes.cpp (continued)\n")


# ================================================================ join_listings: a listing that page breaks cut (PDF)

def _parts(*specs: tuple[str, int], path: str = "Arrays") -> list[dict[str, Any]]:
    """Code blocks of one section from (text, page)."""
    return [{"kind": "code", "text": text, "path": [path], "loc": {"page": page}} for text, page in specs]


def _lines(first: int, n: int) -> str:
    """n lines of 16 words each, numbered from `first`: 24 of them fill a piece of 384 tokens."""
    return "\n".join(f"   x{i} = x{i} + y * z + w - v / u;   // line {i}" for i in range(first, first + n))


def test_a_listing_cut_by_page_breaks_is_one_piece_when_it_fits():
    """The OOP book: 278 listings run on over a page; joined line to line, a listing up to the limit stays whole."""
    doc = _doc({"text": "Here's the listing:", "path": ["Arrays"], "loc": {"page": 5}},
               *_parts(("// sales.cpp\nint main()\n   {", 5), ("   float sales[SIZE];", 6), ("   return 0;\n   }", 7)),
               {"text": "The output:", "path": ["Arrays"], "loc": {"page": 7}})
    drafts = _chunk(doc, join_listings=True)
    assert [d.text for d in drafts] == ["Here's the listing:\n\n// sales.cpp\nint main()\n   {\n   float sales[SIZE];"
                                        "\n   return 0;\n   }\n\nThe output:"]
    assert drafts[0].block_seqs == [0, 1, 2, 3, 4] and (drafts[0].loc.page, drafts[0].loc.page_end) == (5, 7)


def test_each_piece_of_a_long_cut_listing_cites_the_pages_of_its_own_lines():
    """The OOP book's landlord.cpp runs over pages 857 to 867; each of its 13 chunks cited all eleven pages."""
    doc = _doc(*_parts((_lines(0, 40), 10), (_lines(40, 40), 11), (_lines(80, 20), 12)))
    drafts = _chunk(doc, join_listings=True)
    assert [(d.loc.page, d.loc.page_end, d.block_seqs) for d in drafts] == [   # lines 0-23, 24-47, ... 96-99
        (10, None, [0]), (10, 11, [0, 1]), (11, None, [1]), (11, 12, [1, 2]), (12, None, [2])]
    assert "\n".join(d.text for d in drafts) == _lines(0, 100)          # cut as one listing, between lines
    assert {d.loc.page_end for d in _chunk(doc)} == {None}              # without the option: pieces per block


def test_a_listing_s_later_pieces_are_still_named_after_its_first_line():
    doc = _doc(*_parts(("// big.cpp\n" + _lines(0, 40), 3), (_lines(40, 40), 4)))
    drafts = _chunk(doc, join_listings=True, name_pieces=True)
    assert all(d.text.startswith("// big.cpp (continued)\n") for d in drafts[1:])
    assert [(d.loc.page, d.loc.page_end) for d in drafts] == [(3, None), (3, 4), (4, None), (4, None)]


def test_code_on_the_next_page_is_another_listing_after_a_new_file_a_new_section_a_skipped_page_or_text():
    def joined(*blocks: dict[str, Any]) -> list[str]:
        return [d.text for d in _chunk(_doc(*blocks), join_listings=True)]
    assert joined(*_parts(("int a;", 5), ("//fileA.cpp\nint gloVar;", 6))) == ["int a;\n\n//fileA.cpp\nint gloVar;"]
    assert joined(*_parts(("int a;", 5)), *_parts(("int b;", 6), path="Strings")) == ["int a;", "int b;"]
    assert joined(*_parts(("int c;", 7), ("int d;", 9), ("int e;", 9))) == ["int c;\n\nint d;\n\nint e;"]
    assert joined(*_parts(("int f;", 3)), {"text": "Then:", "path": ["Arrays"], "loc": {"page": 3}},
                  *_parts(("int g;", 4))) == ["int f;\n\nThen:\n\nint g;"]


def test_without_join_listings_parts_are_packed_as_blocks():
    """DOCX, PPTX and text files have no page breaks to join across: the option is the PDF chunker's."""
    assert [d.text for d in _chunk(_doc(*_parts(("int a;", 5), ("int b;", 6))))] == ["int a;\n\nint b;"]


def test_the_pdf_chunker_joins_cut_listings(word_tokens):
    from app.ingestion.chunking.chunkers import pdf
    chunked = pdf.chunk(_doc(*_parts(("int main()\n   {", 5), ("   return 0;\n   }", 6))))
    assert [(c.text, c.block_seqs) for c in chunked.chunks] == [("int main()\n   {\n   return 0;\n   }", [0, 1])]
