"""latex_to_plain(): LaTeX the way Mathpix writes it, in the notation pdf_math writes for the PDF's own text."""
import pytest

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


def test_a_command_the_tables_do_not_know_keeps_its_name_and_is_reported():
    unknown = set()
    assert latex_to_plain(r"8 \foo { 7 2 0 0 }", unknown) == "8 foo 7200" and unknown == {"foo"}


def test_mathpix_s_long_division_is_written_as_the_page_draws_it():
    assert latex_to_plain(r"8 \longdiv { 7 2 0 0 }") == "8)7200"


def test_an_index_inside_an_index_gets_brackets():
    assert latex_to_plain(r"C=\sum_{k=1}^{N}(N-k+1) t_{i_{k}}") == "C = ∑_(k=1)^N (N - k + 1)t_(i_k)"


def test_a_comma_inside_a_number_stays_a_number():
    assert latex_to_plain(r"x_{i+1}=48,271 x_{i} \bmod \left(2^{31}-1\right)") == "x_(i+1) = 48,271x_i mod(2^31 - 1)"


def test_a_sum_s_line_is_a_line_between_its_rows():
    """PF1.pdf pages 70 and 73: column sums, the line under the numbers added."""
    assert latex_to_plain("\\begin{array}{r}\n3 \\\\\n+\\quad 5 \\\\\n\\hline 8\n\\end{array}") == "3\n+ 5\n―――\n8"
    latex = r"\begin{aligned} 4_{10} & =00100_{2} \\ +\quad 3_{10} & =00011_{2} \\ " \
            r"\hline 7_{10} & =00111_{2} \end{aligned}"
    assert latex_to_plain(latex) == "4_10 = 00100_2\n+ 3_10 = 00011_2\n" + "―" * 16 + "\n7_10 = 00111_2"


def test_a_table_s_frame_is_not_written():
    assert latex_to_plain(r"\begin{array}{|c|} \hline 1 \\ \hline \hline 2 \\ \hline \end{array}") == "1\n―\n2"


def test_long_arrows_and_fractions_side_by_side():
    """PF1.pdf page 73: fractions next to each other stay apart, so 0/16 0/8 is not read as 0/160/8."""
    latex = r"00110 \Longrightarrow \frac{0}{16} \frac{0}{8} \frac{1}{4} \Longrightarrow 6"
    assert latex_to_plain(latex) == "00110 ⟹ 0/16 0/8 1/4 ⟹ 6"
    assert latex_to_plain(r"2 \frac{1}{2}") == "2 1/2"


def test_a_line_over_several_digits_is_over_each_of_them():
    """PF1.pdf page 80: a repeating binary fraction."""
    assert latex_to_plain(r"0.\overline{0011}_{2}") == "0.0\u03050\u03051\u03051\u0305_2"


def test_a_frame_goes_and_its_content_stays():
    assert latex_to_plain(r"a=\boxed{\mathrm{~b}}") == "a = b"


def test_a_label_over_a_sign_is_a_script_and_over_a_value_is_read_first():
    """PF1.pdf page 31: variable names over their memory boxes, \\stackrel{a}{5}; not 5 to the power a."""
    assert latex_to_plain(r"x \stackrel{\text{def}}{=} y") == "x =^def y"
    latex = r"\mathrm{b}=4 ; \quad \stackrel{\mathrm{a}}{5} \stackrel{\mathrm{~b}}{4}"
    assert latex_to_plain(latex) == "b = 4; a 5 b 4"


def test_a_brace_goes_and_its_label_is_a_script():
    """DataStructures.pdf page 390: log***...* (i times)."""
    latex = r"N \log \overbrace{* * * *}^{i \text { times }}(\log N)"
    assert latex_to_plain(latex) == "N log (* * * *)^(i times)(log N)"


def test_not_joins_the_sign_after_it():
    assert latex_to_plain(r"a \not \in B, x \not= y") == "a ∉ B, x ≠ y"


# Every command Mathpix lists as one it can write (docs.mathpix.com/reference/math-commands, read on 2 Dec 2026),
# its own macros included.
MATHPIX = """Delta Gamma Im Lambda Leftarrow Leftrightarrow Longleftarrow Longleftrightarrow Longrightarrow Omega Phi Pi
Psi Re Rightarrow S Sigma Theta Upsilon Vdash Xi aleph alpha angle approx asymp atop backslash because begin beta beth
bigcap bigcirc bigcup bigodot bigoplus bigotimes biguplus bigvee bigwedge boldsymbol bot bowtie breve bullet cap cdot
cdots check chi circ circlearrowleft circlearrowright circledast cline complement cong coprod cup curlyvee curlywedge
curvearrowleft curvearrowright dagger dashv dddot ddot ddots delta diamond div dot doteq dots downarrow ell emptyset
end epsilon equiv eta exists fallingdotseq forall frac frown gamma geq geqq geqslant gg ggg gtrless gtrsim hat hbar
hline hookleftarrow hookrightarrow imath in infty int iota jmath kappa lambda langle lceil ldots leadsto leftarrow
leftleftarrows leftrightarrow leftrightarrows leftrightharpoons leq leqq leqslant lessdot lessgtr lesssim lfloor ll
llbracket llcorner lll longleftarrow longleftrightarrow longmapsto longrightarrow lrcorner ltimes mapsto mathbb mathbf
mathcal mathfrak mathrm mathscr mho models mp mu multicolumn multimap multirow nVdash nabla nearrow neg neq newline
nexists ni nmid not notin nprec npreceq nsim nsubseteq nsucc nsucceq nsupseteq nu nvdash nwarrow odot oiiint oiint
oint omega ominus operatorname oplus oslash otimes overbrace overleftarrow overleftrightarrow overline parallel
partial perp phi pi pitchfork pm prec preccurlyeq preceq precsim prime prod propto psi qquad quad rangle rceil rfloor
rho rightarrow rightleftarrows rightleftharpoons rightrightarrows rightsquigarrow risingdotseq rrbracket rtimes
searrow sigma sim simeq smile sqcap sqcup sqrt sqsubset sqsubseteq sqsupset sqsupseteq square stackrel star subset
subseteq subsetneq succ succcurlyeq succeq succsim sum supset supseteq supseteqq supsetneq supsetneqq swarrow tau
textrm therefore theta tilde times top triangle triangleleft triangleq triangleright underbrace underline underset
unlhd unrhd uparrow uplus vDash varepsilon varliminf varlimsup varnothing varphi varpi varrho varsigma varsubsetneqq
vartheta vdash vdots vec vee wedge widehat widetilde wp xi zeta
longdiv Perp Varangle varangle AA longrightleftharpoons""".split()


@pytest.mark.parametrize("name", MATHPIX)
def test_every_command_mathpix_can_write_is_known(name):
    unknown = set()
    latex_to_plain(rf"x \{name}{{a}}{{b}} y", unknown)
    assert unknown == set()
