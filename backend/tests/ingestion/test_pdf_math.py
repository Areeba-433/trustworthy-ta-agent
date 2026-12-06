"""restore_symbols() and mark_scripts(): the math a PDF prints keeps its meaning in the text.

DataStructures.pdf: "Theta1(N log N)" for Θ(N log N); "O(N 2 )" for O(N²); "A1 through A4" for A₁ through A₄;
"usually 1 2 )" for ½. The test pages print scripts the way that book does: smaller, and higher or lower.
"""
from app.ingestion.contract import Block, Location
from app.ingestion.pdf_math import mark_scripts, restore_symbols
from conftest import write_pdf


def _block(text: str, kind: str = "paragraph", **extra) -> Block:
    return Block(seq=0, kind=kind, text=text, heading_path=["Book"], loc=Location(page=1), extra=extra)


def _page(tmp_path, content: str):
    return write_pdf(tmp_path / "math.pdf", [f"BT {content} ET"], fonts=("Times-Roman",))


def _marked(path, text: str, kind: str = "paragraph") -> str:
    return mark_scripts([_block(text, kind)], path)[0].text


# ======================================================================== symbol names

def test_a_greek_letter_s_name_becomes_the_letter():
    blocks = restore_symbols([_block("T(N) = Theta1(N log N), N 3 = Omega1(N 2 ), increaseKey(p,Delta1), Phi1(T)"),
                              _block("Exercise 7.2: Ta1 and Tb1 are two of the arrays")])
    assert blocks[0].text == "T(N) = Θ(N log N), N 3 = Ω(N 2 ), increaseKey(p,Δ), Φ(T)"
    assert blocks[1].text == "Exercise 7.2: Ta1 and Tb1 are two of the arrays"     # names that are no letter


def test_a_bullet_s_name_goes_where_the_item_starts_and_is_a_bullet_inside_a_line():
    blocks = restore_symbols([_block("- a114 Chapter 4 includes implementation of the AVL tree", "list_item"),
                              _block("a114 iterator begin( ) a114 const_iterator begin( ) const", "code")])
    assert blocks[0].text == "- Chapter 4 includes implementation of the AVL tree"
    assert blocks[1].text == "iterator begin( ) • const_iterator begin( ) const"     # a list Docling took for code


def test_code_rebuilt_from_the_pdf_keeps_its_own_characters():
    block = _block("double Theta1 = a114;", "code", lines_from="pdf_text")
    assert restore_symbols([block])[0].text == "double Theta1 = a114;"



def test_the_symbol_font_s_private_use_codes_become_their_characters_in_code_too():
    """The OOP book: an arrow's shaft (U+F8E7) in its notes beside program output, and "©" (U+F8E9) on the
    copyright page, showed as boxes. The heading path gets the heading's characters too."""
    copyright = Block(seq=0, kind="heading", text="Copyright \uf8e9 2002 by Sams", loc=Location(page=3),
                      heading_path=["Book", "Copyright \uf8e9 2002 by Sams"])
    blocks = restore_symbols([_block("Data is 1066 \u2190\uf8e7\uf8e7\uf8e7 object s1 displayed"), copyright,
                              _block("x = a; // \uf8eb", "code", lines_from="pdf_text")])
    assert blocks[0].text == "Data is 1066 ←⎯⎯⎯ object s1 displayed"
    assert blocks[1].text == "Copyright © 2002 by Sams" and blocks[1].heading_path == ["Book", "Copyright © 2002 by Sams"]
    assert blocks[2].text == "x = a; // ⎛"


# ======================================================================== exponents, indexes and fractions

def test_a_raised_exponent_gets_a_caret(tmp_path):
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (grows as O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\) here) Tj")
    assert _marked(path, "grows as O(N 2 ) here") == "grows as O(N^2) here"


def test_a_size_set_by_the_text_matrix_counts_too(tmp_path):
    """DataStructures.pdf sets every font to size 1 and scales the text instead: 9.9 times, 7.6 for a script."""
    path = _page(tmp_path, r"/F1 1 Tf 10 0 0 10 72 700 Tm (grows as O\(N) Tj 7 0 0 7 127.54 703.6 Tm (2) Tj "
                           r"10 0 0 10 131.04 700 Tm (\) here) Tj")
    assert _marked(path, "grows as O(N 2 ) here") == "grows as O(N^2) here"


def test_a_lowered_index_gets_an_underscore_and_a_longer_script_brackets(tmp_path):
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (elements A) Tj /F1 7 Tf -1.5 Ts (1) Tj /F1 10 Tf 0 Ts "
                           r"( through 2) Tj /F1 7 Tf 3.6 Ts (N+1) Tj /F1 10 Tf 0 Ts ( and more) Tj")
    assert _marked(path, "elements A1 through 2 N+1 and more") == "elements A_1 through 2^(N+1) and more"


def test_a_stacked_fraction_is_written_with_a_slash(tmp_path):
    """Book page 85: "(which is usually ½)", the 1 above the 2."""
    path = _page(tmp_path, r"/F1 10 Tf 1 0 0 1 72 700 Tm (is usually ) Tj /F1 7 Tf 1 0 0 1 112.94 703.9 Tm (1) Tj "
                           r"1 0 0 1 112.94 696.5 Tm (2) Tj /F1 10 Tf 1 0 0 1 117.5 700 Tm (\).) Tj")
    assert _marked(path, "is usually 1 2 ).") == "is usually 1/2)."


def test_a_fraction_that_starts_a_line_is_measured_against_its_own_line(tmp_path):
    """Book page 482: "... first fit uses" ends one line, "17/10 (M - 1) bins" starts the next."""
    first = "There exist sequences of items, of many sizes, such that first fit uses"
    path = _page(tmp_path, rf"/F1 10 Tf 1 0 0 1 72 700 Tm ({first}) Tj /F1 7 Tf 1 0 0 1 72 692 Tm (17) Tj "
                           r"1 0 0 1 72 684.5 Tm (10) Tj /F1 10 Tf 1 0 0 1 80 688 Tm (\(M - 1\) bins.) Tj")
    assert _marked(path, f"{first} 17 10 (M - 1) bins.") == f"{first} 17/10 (M - 1) bins."


def test_a_fraction_is_found_when_the_pdf_lost_the_character_after_it(tmp_path):
    """Book page 482: "items of size 1/7 + ϵ," where the PDF's text has no ϵ (a math font without a name for it)."""
    path = _page(tmp_path, r"/F1 10 Tf 1 0 0 1 72 700 Tm (items of size ) Tj /F1 7 Tf 1 0 0 1 128.6 703.9 Tm (1) Tj "
                           r"1 0 0 1 128.6 696.5 Tm (7) Tj /F1 10 Tf 1 0 0 1 133.5 700 Tm (+ , followed) Tj")
    assert _marked(path, "items of size 1 7 + ϵ, followed") == "items of size 1/7 + ϵ, followed"


def test_a_script_at_the_end_of_a_block_is_found_without_the_next_block_s_words(tmp_path):
    """Book page 77: "fragment is O(N²):", the listing that follows is the next block."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (fragment is O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts "
                           r"(\): for) Tj")
    assert _marked(path, "fragment is O(N 2 ):") == "fragment is O(N^2):"


def test_a_script_marks_one_place_even_when_another_block_reads_the_same(tmp_path):
    """DataStructures.pdf page 22 prints log_A B (A lowered) and below it log AB (no script). Spaces aside, both
    read "logAB", so the lowered A went to both: log_AB means log base A of B. It belongs to the first only."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (log) Tj /F1 7 Tf -1.5 Ts (A) Tj /F1 10 Tf 0 Ts ( B = 1) Tj "
                           r"0 -20 Td (log AB = 1) Tj")
    blocks = mark_scripts([_block("log A B = 1", "formula"), _block("logAB = 1", "formula")], path)
    assert [b.text for b in blocks] == ["log_A B = 1", "logAB = 1"]


def test_the_same_script_printed_twice_is_marked_in_both_places(tmp_path):
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\)) Tj "
                           r"0 -20 Td (O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\)) Tj")
    blocks = mark_scripts([_block("O(N 2 )"), _block("O(N 2 )")], path)
    assert [b.text for b in blocks] == ["O(N^2)", "O(N^2)"]


def test_a_footnote_s_mark_is_left_as_it_is(tmp_path):
    """Book page 188: "The basic B-tree³ is described here": the 3 is a footnote, not a power."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (The basic B-tree) Tj /F1 7 Tf 3.6 Ts (3) Tj /F1 10 Tf 0 Ts "
                           r"( is described) Tj")
    assert _marked(path, "The basic B-tree 3 is described") == "The basic B-tree 3 is described"


def test_digits_the_pdf_prints_like_the_text_stay_as_they_are(tmp_path):
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (grows as O\(N 2\) here) Tj")
    assert _marked(path, "grows as O(N 2 ) here") == "grows as O(N 2 ) here"


def test_code_rebuilt_from_the_pdf_is_never_changed(tmp_path):
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (grows as O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\) here) Tj")
    block = _block("grows as O(N 2 ) here", "code", lines_from="pdf_text")
    assert mark_scripts([block], path)[0].text == "grows as O(N 2 ) here"


def test_a_block_docling_called_code_keeps_its_text_when_it_is_code(tmp_path):
    """DataStructures.pdf prints C++'s ^ as a small raised wedge: "a ∧ i" in a comment is no exponent."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (sum += x; // O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\)) Tj")
    assert _marked(path, "sum += x; // O(N 2 )", kind="code") == "sum += x; // O(N 2 )"


def test_a_block_docling_called_code_gets_its_scripts_when_it_is_no_code(tmp_path):
    """The sum on DataStructures.pdf page 313: Docling calls it code, and it was the one formula the fix missed."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (T\(N\) = O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\)) Tj")
    assert _marked(path, "T(N) = O(N 2 )", kind="code") == "T(N) = O(N^2)"


def test_a_text_block_gets_its_scripts_even_when_it_reads_like_code(tmp_path):
    """Only Docling's code label is checked: prose has "for" and "if" too, and pseudocode in a book prints real
    indexes ("dist(p_i, p_j)")."""
    path = _page(tmp_path, r"/F1 10 Tf 72 700 Td (x = O\(N) Tj /F1 7 Tf 3.6 Ts (2) Tj /F1 10 Tf 0 Ts (\);) Tj")
    assert _marked(path, "x = O(N 2 );") == "x = O(N^2);"
