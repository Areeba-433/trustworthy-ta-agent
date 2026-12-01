"""latex_to_plain(): LaTeX the way Mathpix writes it, in the notation pdf_math writes for the PDF's own text."""
from app.ingestion.latex_notation import latex_to_plain


def test_scripts_get_a_caret_or_an_underscore_and_a_longer_one_brackets():
    assert latex_to_plain(r"\sum_{i=0}^{N} 2^{i}=2^{N+1}-1") == "∑_(i=0)^N 2^i = 2^(N+1) - 1"


def test_a_fraction_gets_a_slash_and_a_longer_part_brackets():
    assert latex_to_plain(r"S=\frac{1}{2}+\frac{2}{2^{2}}+\frac{A^{N+1}-1}{A-1}+\cdots") == \
        "S = 1/2 + 2/(2^2) + (A^(N+1) - 1)/(A - 1) + …"


def test_letters_side_by_side_stay_together():
    assert latex_to_plain(r"2 S-A S=1") == "2S - AS = 1"


def test_a_script_inside_a_script():
    assert latex_to_plain(r"O\left(N^{\log _{2} 3}\right)=O\left(N^{1.59}\right)") == "O(N^(log_2 3)) = O(N^1.59)"


def test_symbols_greek_letters_and_functions_become_characters_and_words():
    assert latex_to_plain(r"\Theta(N \log N) \leq \log (A B)=\log A+\log B") == "Θ(N log N) ≤ log(AB) = log A + log B"


def test_words_in_a_script_keep_their_spaces():
    assert latex_to_plain(r"C_{\text {best }}(n) \leq C_{\text {worst }}(n)") == "C_best(n) ≤ C_worst(n)"


def test_letters_in_upright_type_are_just_letters():
    assert latex_to_plain(r"A=\mathrm{x}, \mathrm{~y}, \mathrm{z}") == "A = x, y, z"


def test_each_row_of_an_aligned_formula_is_a_line():
    latex = r"""\begin{aligned}
f(n) & =\min _{1 \leq k \leq n}\left\{a_{k}+f(n-k)\right\} \\
& =a_{1}+f(n-1)
\end{aligned}"""
    assert latex_to_plain(latex) == "f(n) = min_(1≤k≤n) {a_k + f(n - k)}\n= a_1 + f(n - 1)"


def test_a_minus_that_starts_a_part_is_a_sign_not_a_subtraction():
    assert latex_to_plain(r"-x+\left(-1\right)^{n}") == "-x + (-1)^n"


def test_a_command_the_tables_do_not_know_keeps_its_name():
    assert latex_to_plain(r"8 \longdiv { 7 2 0 0 }") == "8 longdiv 7200"


def test_an_index_inside_an_index_gets_brackets():
    assert latex_to_plain(r"C=\sum_{k=1}^{N}(N-k+1) t_{i_{k}}") == "C = ∑_(k=1)^N (N - k + 1)t_(i_k)"


def test_a_comma_inside_a_number_stays_a_number():
    assert latex_to_plain(r"x_{i+1}=48,271 x_{i} \bmod \left(2^{31}-1\right)") == "x_(i+1) = 48,271x_i mod(2^31 - 1)"
