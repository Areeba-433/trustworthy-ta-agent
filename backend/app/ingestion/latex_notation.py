"""latex_to_plain(): LaTeX from a formula reader (Mathpix) in the notation the rest of the pipeline writes.

Students search the chunk text and the embedding model reads it, so every format writes math one way, the way
pdf_math writes the PDF's own text: a raised part after a caret, a lowered part after an underscore, a fraction with
a slash, a part that is more than one word or number in brackets, symbols as their characters:

    \\sum_{i=0}^{N} A^{i}=\\frac{A^{N+1}-1}{A-1}   ->   ∑_(i=0)^N A^i = (A^(N+1) - 1)/(A - 1)

The LaTeX itself is kept beside the text (extra["latex"]), so nothing is lost by writing it this way. The tables
cover every command Mathpix lists as one it can write (docs.mathpix.com/reference/math-commands, its own macros
included); a command they do not know keeps its name ("\\foo" -> "foo"), so nothing is dropped without a trace, and
is reported to the caller, so the formula step's log can name it.
"""
import re
import unicodedata
from dataclasses import dataclass

_GREEK = {"alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ",
          "eta": "η", "theta": "θ", "vartheta": "ϑ", "iota": "ι", "kappa": "κ", "lambda": "λ", "mu": "μ", "nu": "ν",
          "xi": "ξ", "pi": "π", "varpi": "ϖ", "rho": "ρ", "varrho": "ϱ", "sigma": "σ", "varsigma": "ς", "tau": "τ",
          "upsilon": "υ", "phi": "φ", "varphi": "φ", "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ",
          "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ", "Upsilon": "Υ", "Phi": "Φ", "Psi": "Ψ",
          "Omega": "Ω"}
_RELATIONS = {"leq": "≤", "le": "≤", "leqslant": "≤", "geq": "≥", "ge": "≥", "geqslant": "≥", "neq": "≠", "ne": "≠",
              "approx": "≈", "equiv": "≡", "sim": "~", "simeq": "≃", "cong": "≅", "propto": "∝", "ll": "≪", "gg": "≫",
              "in": "∈", "notin": "∉", "ni": "∋", "subset": "⊂", "subseteq": "⊆", "supset": "⊃", "supseteq": "⊇",
              "to": "→", "rightarrow": "→", "leftarrow": "←", "gets": "←", "Rightarrow": "⇒", "Leftarrow": "⇐",
              "leftrightarrow": "↔", "Leftrightarrow": "⇔", "iff": "⇔", "implies": "⇒", "mapsto": "↦", "mid": "|",
              "longrightarrow": "⟶", "longleftarrow": "⟵", "longleftrightarrow": "⟷", "Longrightarrow": "⟹",
              "Longleftarrow": "⟸", "Longleftrightarrow": "⟺", "longmapsto": "⟼", "uparrow": "↑", "downarrow": "↓",
              "nearrow": "↗", "nwarrow": "↖", "searrow": "↘", "swarrow": "↙", "hookleftarrow": "↩",
              "hookrightarrow": "↪", "leftleftarrows": "⇇", "rightrightarrows": "⇉", "leftrightarrows": "⇆",
              "rightleftarrows": "⇄", "leftrightharpoons": "⇋", "rightleftharpoons": "⇌", "longrightleftharpoons": "⇌",
              "leadsto": "⇝", "rightsquigarrow": "⇝", "circlearrowleft": "↺", "circlearrowright": "↻",
              "curvearrowleft": "↶", "curvearrowright": "↷", "multimap": "⊸", "asymp": "≍", "doteq": "≐",
              "fallingdotseq": "≒", "risingdotseq": "≓", "triangleq": "≜", "geqq": "≧", "leqq": "≦", "ggg": "⋙",
              "lll": "⋘", "gtrless": "≷", "lessgtr": "≶", "gtrsim": "≳", "lesssim": "≲", "lessdot": "⋖", "prec": "≺",
              "preceq": "⪯", "preccurlyeq": "≼", "precsim": "≾", "succ": "≻", "succeq": "⪰", "succcurlyeq": "≽",
              "succsim": "≿", "nprec": "⊀", "npreceq": "⋠", "nsucc": "⊁", "nsucceq": "⋡", "nsim": "≁", "nmid": "∤",
              "nsubseteq": "⊈", "nsupseteq": "⊉", "subsetneq": "⊊", "supsetneq": "⊋", "supseteqq": "⫆",
              "supsetneqq": "⫌", "varsubsetneqq": "⫋", "sqsubset": "⊏", "sqsubseteq": "⊑", "sqsupset": "⊐",
              "sqsupseteq": "⊒", "parallel": "∥", "models": "⊨", "vdash": "⊢", "dashv": "⊣", "Vdash": "⊩",
              "vDash": "⊨", "nvdash": "⊬", "nVdash": "⊮", "bowtie": "⋈", "pitchfork": "⋔", "frown": "⌢",
              "smile": "⌣"}
_BINARY = {"times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓", "ast": "∗", "star": "⋆", "circ": "∘",
           "cup": "∪", "cap": "∩", "setminus": "∖", "oplus": "⊕", "otimes": "⊗", "wedge": "∧", "land": "∧",
           "vee": "∨", "lor": "∨", "bmod": "mod", "bigcirc": "◯", "bullet": "•", "diamond": "⋄", "odot": "⊙",
           "ominus": "⊖", "oslash": "⊘", "circledast": "⊛", "sqcap": "⊓", "sqcup": "⊔", "uplus": "⊎", "ltimes": "⋉",
           "rtimes": "⋊", "curlyvee": "⋎", "curlywedge": "⋏", "triangleleft": "◁", "triangleright": "▷",
           "unlhd": "⊴", "unrhd": "⊵"}
_BIG = {"sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "oint": "∮", "bigcup": "⋃", "bigcap": "⋂",
        "bigoplus": "⨁", "bigvee": "⋁", "bigwedge": "⋀", "iiint": "∭", "oiint": "∯", "oiiint": "∰", "bigodot": "⨀",
        "bigotimes": "⨂", "biguplus": "⨄"}
_FUNCTIONS = {"log", "lg", "ln", "exp", "sin", "cos", "tan", "cot", "sec", "csc", "arcsin", "arccos", "arctan",
              "sinh", "cosh", "tanh", "max", "min", "lim", "sup", "inf", "limsup", "liminf", "arg", "det", "dim",
              "gcd", "deg", "ker", "hom", "Pr", "mod"}
_LIMITS = {"varliminf": "liminf", "varlimsup": "limsup"}
_SYMBOLS = {"infty": "∞", "partial": "∂", "nabla": "∇", "forall": "∀", "exists": "∃", "neg": "¬", "lnot": "¬",
            "emptyset": "∅", "varnothing": "∅", "prime": "′", "ell": "ℓ", "hbar": "ℏ", "aleph": "ℵ", "dagger": "†",
            "cdots": "…", "ldots": "…", "dots": "…", "dotsc": "…", "dotsb": "…", "vdots": "⋮", "ddots": "⋱",
            "lfloor": "⌊", "rfloor": "⌋", "lceil": "⌈", "rceil": "⌉", "langle": "⟨", "rangle": "⟩", "vert": "|",
            "lvert": "|", "rvert": "|", "Vert": "‖", "lVert": "‖", "rVert": "‖", "backslash": "\\", "angle": "∠",
            "triangle": "△", "square": "□", "top": "⊤", "bot": "⊥", "perp": "⊥", "checkmark": "✓", "Re": "ℜ",
            "Im": "ℑ", "S": "§", "beth": "ℶ", "complement": "∁", "imath": "ı", "jmath": "ȷ", "mho": "℧",
            "nexists": "∄", "wp": "℘", "because": "∵", "therefore": "∴", "llbracket": "⟦", "rrbracket": "⟧",
            "llcorner": "⌞", "lrcorner": "⌟", "Perp": "⫫", "varangle": "∢", "Varangle": "∢", "AA": "Å"}
# accents: a combining mark after each character, so a line over several (a repeating decimal) stays one line
_ACCENTS = {"overline": "\u0305", "bar": "\u0304", "hat": "\u0302", "widehat": "\u0302", "tilde": "\u0303",
            "widetilde": "\u0303", "vec": "\u20d7", "overrightarrow": "\u20d7", "overleftarrow": "\u20d6",
            "overleftrightarrow": "\u20e1", "dot": "\u0307", "ddot": "\u0308", "dddot": "\u20db", "breve": "\u0306",
            "check": "\u030c", "acute": "\u0301", "grave": "\u0300", "mathring": "\u030a", "underline": "\u0332"}
_RULES = {"hline", "hdashline", "toprule", "midrule", "bottomrule", "cline"}      # a table's lines: \cline{1-2}
_CONTENT = {"boxed", "fbox", "smash"}               # the frame or the trick goes, what is inside stays
_HIDDEN = {"phantom", "hphantom", "vphantom"}       # room kept for what is inside, nothing printed
_OVER = {"stackrel": "^", "overset": "^", "underset": "_"}
_ESCAPED = {"{": "{", "}": "}", "%": "%", "&": "&", "_": "_", "#": "#", "$": "$", "|": "‖", ",": " ", ";": " ",
            ":": " ", " ": " ", "!": ""}
_SPACES = {"quad", "qquad", "enspace", "thinspace", "medspace", "thickspace", "space", "nobreakspace"}
_STYLES = {"mathrm", "mathit", "mathbf", "mathsf", "mathtt", "mathcal", "mathscr", "mathfrak", "boldsymbol", "bm",
           "operatorname", "textbf", "textit", "textrm", "textsf", "texttt", "emph", "displaystyle", "textstyle",
           "scriptstyle", "mathbb"}
_TEXT = {"text", "textrm", "textit", "textbf", "textsf", "texttt", "mbox", "hbox", "emph", "textnormal"}
_SIZES = {"left", "right", "big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr", "Biggl",
          "Biggr", "middle"}
_IGNORED = {"limits", "nolimits", "nonumber", "notag", "label", "displaystyle", "textstyle", "scriptstyle"}
_OPEN, _CLOSE = set("([{⌊⌈⟨⟦"), set(")]}⌋⌉⟩⟧")
_REL_CHARS, _BIN_CHARS, _PUNCT = set("=<>≤≥≠≈≡→⇒∈"), set("+-*±∓×÷·∗"), set(",;")    # "/": no spaces, as in 1/2
_CELLS = {"array": ", ", "matrix": ", ", "pmatrix": ", ", "bmatrix": ", ", "vmatrix": ", ", "Bmatrix": ", ",
          "smallmatrix": ", "}       # other environments (aligned, cases, gathered, split): & only aligns, it goes
_BRACKETS = {"pmatrix": "()", "bmatrix": "[]", "vmatrix": "||", "Bmatrix": "{}"}
_TOKEN = re.compile(r"\\([A-Za-z]+)\*?|\\(.)|([{}^_&])|(\s+)|(.)", re.S)
_RULE, _RULE_MAX = "―", 20  # a table's line between rows (a sum's line): as wide as the widest row, at most 20
_MARKS = "\u0300-\u036f\u20d0-\u20ff"      # combining marks: an accent belongs to its character


@dataclass
class _Piece:
    kind: str          # atom, rel, bin, punct, open, close, big, func, text, space, row
    text: str
    apart: bool = False     # a fraction or a stacked label: a space from a number or letter beside it ("0/16 0/8")


def latex_to_plain(latex: str, unknown: set[str] | None = None) -> str:
    """The formula in plain notation; one line per row of a multi-line formula. The names of commands the tables do
    not know are added to `unknown`, when given."""
    tokens = [m for m in _TOKEN.finditer(latex.strip())]
    parser = _Parser(tokens)
    pieces = parser.expression(set())
    if unknown is not None:
        unknown |= parser.unknown
    return "\n".join(line.strip() for line in _loose(pieces).split("\n") if line.strip())


def part(text: str) -> str:
    """A script or a fraction's part: in brackets unless it is one word or number (as pdf_math writes it)."""
    return text if re.fullmatch(rf"-?(?:[^\W_]|[.′{_MARKS}])+|\S[{_MARKS}]*", text) or _wrapped(text) else f"({text})"


def _wrapped(text: str) -> bool:
    if not (text.startswith("(") and text.endswith(")")):
        return False
    depth = 0
    for n, ch in enumerate(text):
        depth += {"(": 1, ")": -1}.get(ch, 0)
        if depth == 0 and n < len(text) - 1:
            return False
    return True


class _Parser:
    def __init__(self, tokens: list[re.Match]):
        self.tokens, self.at, self.unknown = tokens, 0, set()

    def peek(self) -> re.Match | None:
        while self.at < len(self.tokens) and self.tokens[self.at].group(4):     # spaces mean nothing in math
            self.at += 1
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> re.Match:
        token = self.peek()
        self.at += 1
        return token

    def expression(self, stop: set[str]) -> list[_Piece]:
        """Pieces up to a token in stop ("}", "&", "\\\\", "end"), which is left for the caller."""
        pieces: list[_Piece] = []
        while (token := self.peek()) is not None and _name(token) not in stop:
            if token.group(3) in ("^", "_"):
                self.take()
                base = pieces.pop() if pieces else _Piece("atom", "")
                if base.kind in ("rel", "bin", "punct", "open", "close"):
                    pieces.append(base)
                    base = _Piece("atom", "")
                pieces.append(_Piece("big" if base.kind == "big" else "func" if base.kind == "func" else "atom",
                                     base.text + token.group(3) + part(self.script())))
                continue
            piece = self.atom()
            if piece is not None:
                pieces.append(piece)
        return pieces

    def script(self) -> str:
        token = self.peek()
        if token is not None and token.group(3) == "{":
            self.take()
            text = _tight(self.expression({"}"}))
            self.take()
            return text
        piece = self.atom()
        return _tight([piece]) if piece else ""

    def group(self) -> list[_Piece]:
        """A {...} argument, or the single token that stands for one."""
        token = self.peek()
        if token is not None and token.group(3) == "{":
            self.take()
            pieces = self.expression({"}"})
            self.take()
            return pieces
        piece = self.atom()
        return [piece] if piece else []

    def raw_group(self) -> str:
        """A {...} argument as its source text (an environment's name, a column list)."""
        token = self.peek()
        if token is None or token.group(3) != "{":
            return ""
        self.take()
        depth, out = 1, []
        while self.at < len(self.tokens):
            token = self.tokens[self.at]
            self.at += 1
            depth += {"{": 1, "}": -1}.get(token.group(3) or "", 0)
            if depth == 0:
                break
            out.append(token.group(0))
        return "".join(out)

    def text_group(self) -> str:
        """\\text{...}: words, spaces kept; a $...$ inside is ignored as math markers."""
        source = self.raw_group()
        return re.sub(r"\s+", " ", source.replace("~", " ").replace("$", ""))

    def atom(self) -> _Piece | None:
        token = self.take()
        if token is None:                         # the LaTeX ended early ("x^")
            return None
        if token.group(3) == "{":
            pieces = self.expression({"}"})
            self.take()
            return _Piece("atom", _loose(pieces))
        if token.group(3) in ("}", "&", "^", "_"):     # stray: nothing to write
            return None
        if token.group(2) is not None:            # \{ \, \\ ...
            char = token.group(2)
            if char == "\\":
                return _Piece("row", "\n")
            text = _ESCAPED.get(char, char)
            return _Piece("space", " ") if text == " " else _classify(text) if text else None
        if token.group(5) is not None:
            return _classify(token.group(5).replace("−", "-").replace("~", " ")) if token.group(5) != "~" \
                else _Piece("space", " ")
        return self.command(token.group(1))

    def command(self, name: str) -> _Piece | None:
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            top, bottom = _loose(self.group()), _loose(self.group())
            return _Piece("atom", f"{part(top)}/{part(bottom)}", apart=True)
        if name == "binom":
            top, bottom = _loose(self.group()), _loose(self.group())
            return _Piece("atom", f"C({top}, {bottom})")
        if name == "sqrt":
            index = ""
            if (token := self.peek()) is not None and token.group(5) == "[":
                self.take()
                index = _tight(self.expression({"]"}))
                self.take()
            return _Piece("atom", f"{index}√{part(_loose(self.group()))}")
        if name in _TEXT:
            return _Piece("text", self.text_group())
        if name in _STYLES:
            if name in ("displaystyle", "textstyle", "scriptstyle"):
                return None
            return _Piece("atom", _loose(self.group()))
        if name in _SIZES:                         # \left( -> the bracket itself; \left. -> nothing
            token = self.peek()
            if token is not None and token.group(5) == ".":
                self.take()
                return None
            return self.atom() if token is not None else None
        if name in _ACCENTS:
            inner = _loose(self.group())
            return _Piece("atom", "".join(c + _ACCENTS[name] if c.strip() else c for c in inner))
        if name in _CONTENT:
            return _Piece("atom", _loose(self.group()))
        if name in _HIDDEN:
            self.group()
            return None
        if name in ("overbrace", "underbrace"):    # the brace goes; its label follows as a script: (x+y)^(n times)
            return _Piece("atom", part(_loose(self.group())))
        if name in _OVER:      # a label over a sign is a script (\stackrel{def}{=} -> "=^def"); over a value it is
            top, base = _tight(self.group()), self.group()     # read first (PF1.pdf p. 31: \stackrel{a}{5} -> "a 5")
            if len(base) == 1 and base[0].kind in ("rel", "bin", "big", "func"):
                return _Piece(base[0].kind, base[0].text + _OVER[name] + part(top))
            below = _loose(base)
            return _Piece("atom", f"{top} {below}" if name != "underset" else f"{below} {top}", apart=True)
        if name == "not":                          # \not= -> ≠, \not\in -> ∉: the slash joins the sign after it
            piece = self.atom()
            return piece and _Piece(piece.kind, unicodedata.normalize("NFC", piece.text + "\u0338"))
        if name == "longdiv":                      # Mathpix's long division, 8 \longdiv{7200}: as the page draws it
            return _Piece("atom", ")" + _loose(self.group()))
        if name in ("multicolumn", "multirow"):    # a table's cell over several columns or rows: the cell's content
            self.raw_group(), self.raw_group()
            return _Piece("atom", _loose(self.group()))
        if name in _RULES:                         # a line with no row to go under: nothing to write
            if name == "cline":
                self.raw_group()
            return None
        if name == "newline":
            return _Piece("row", "\n")
        if name == "atop":                         # {a \atop b}: one over the other, read in order
            return _Piece("space", " ")
        if name == "begin":
            return self.environment(self.raw_group())
        if name == "end":                          # an \end{...} without its \begin
            self.raw_group()
            return None
        if name in ("pmod", "mod"):
            return _Piece("text", f"(mod {_loose(self.group())})") if name == "pmod" else _Piece("func", "mod")
        if name == "tag":
            return _Piece("text", f"({self.text_group()})")
        if name in _IGNORED:
            if name == "label":
                self.raw_group()
            return None
        if name in _SPACES:
            return _Piece("space", " ")
        if name in _GREEK:
            return _Piece("atom", _GREEK[name])
        if name in _RELATIONS:
            return _Piece("rel", _RELATIONS[name])
        if name in _BINARY:
            return _Piece("bin" if name != "bmod" else "func", _BINARY[name])
        if name in _BIG:
            return _Piece("big", _BIG[name])
        if name in _FUNCTIONS:
            return _Piece("func", name)
        if name in _LIMITS:
            return _Piece("func", _LIMITS[name])
        if name in _SYMBOLS:
            return _classify(_SYMBOLS[name])
        self.unknown.add(name)
        return _Piece("func", name)                # unknown: its name, between spaces, so nothing vanishes

    def environment(self, name: str) -> _Piece:
        base = name.rstrip("*")
        if base == "array":
            self.raw_group()                       # the column list: {ll}
        cell = _CELLS.get(base, " ")
        rows: list[str | None] = []            # None: a table's line under the row before it (\hline)
        cells: list[str] = []
        while (token := self.peek()) is not None:
            while not cells and token is not None and _name(token) in _RULES:
                self.take()
                if _name(token) == "cline":
                    self.raw_group()
                rows.append(None)
                token = self.peek()
            pieces = self.expression({"&", "\\\\", "end"})
            cells.append(_loose(pieces))
            token = self.take()
            if token is None or _name(token) == "end":
                self.raw_group()
                break
            if _name(token) == "\\\\":
                rows.append(cell.join(c for c in cells if c) if cell != " " else " ".join(cells))
                cells = []
        rows.append(cell.join(c for c in cells if c) if cell != " " else " ".join(cells))
        written = [r for r in rows if r is not None and r.strip()]
        if base in _BRACKETS:
            left, right = _BRACKETS[base]
            return _Piece("atom", left + "; ".join(written) + right)
        if base == "cases":
            return _Piece("atom", "{ " + "; ".join(written) + " }")
        lines: list[str | None] = []
        for row in rows:                           # a line over the first row or under the last frames the table;
            if row is not None and row.strip():    # between rows it is a sum's line, written once
                lines.append(row)
            elif row is None and lines and lines[-1] is not None:
                lines.append(None)
        if lines and lines[-1] is None:
            lines.pop()
        rule = _RULE * min(_RULE_MAX, max(len(r) for r in written)) if written else ""
        out = [rule if r is None else r for r in lines]
        return _Piece("atom", "\n".join(out))


def _name(token: re.Match) -> str:
    if token.group(1):
        return token.group(1)
    if token.group(2) == "\\":
        return "\\\\"
    return token.group(3) or token.group(5) or ""


def _classify(text: str) -> _Piece:
    if text in _REL_CHARS:
        return _Piece("rel", text)
    if text in _BIN_CHARS:
        return _Piece("bin", text)
    if text in _PUNCT:
        return _Piece("punct", text)
    if text in _OPEN:
        return _Piece("open", text)
    if text in _CLOSE:
        return _Piece("close", text)
    return _Piece("atom", text)


def _tight(pieces: list[_Piece]) -> str:
    """A script: no spaces around signs ("i=0", "N+1"); words in \\text keep a space from a word beside them
    ("i times")."""
    out: list[str] = []
    before: _Piece | None = None
    for p in pieces:
        if p.kind == "space":
            continue
        text = p.text.strip() if p.kind == "text" else f" {p.text} " if p.kind in ("func", "big") else p.text
        if "text" in (p.kind, before and before.kind) and out and out[-1][-1:].isalnum() and text[:1].isalnum():
            text = " " + text
        out.append(text)
        before = p
    return re.sub(r"\s+", " ", "".join(out)).replace("( ", "(").replace(" )", ")").strip()


def _loose(pieces: list[_Piece]) -> str:
    """An expression: spaces around relations and binary signs, after commas and after ∑ or log."""
    out: list[str] = []
    before: _Piece | None = None
    for p in pieces:
        if p.kind == "row":
            out.append("\n")
            before = None
            continue
        if p.kind == "space":
            out.append(" ")
            continue
        unary = p.kind == "bin" and p.text in "+-±∓" and (
            before is None or before.kind in ("rel", "bin", "open", "punct", "big", "func"))
        if p.kind == "rel" or (p.kind == "bin" and not unary):
            out.append(f" {p.text} ")
        elif p.kind == "punct":
            out.append(f"{p.text} ")
        elif p.kind == "text":
            words = p.text.strip()
            if words:
                out.append(f" {words} ")
        elif p.kind in ("big", "func"):
            out.append(f" {p.text} ")
        elif p.kind == "open" and before is not None and before.kind == "func" and p.text == "(":
            if out and out[-1].endswith(" "):
                out[-1] = out[-1].rstrip()
            out.append(p.text)
        else:
            if before is not None and before.kind == "atom" and p.kind == "atom" and (before.apart or p.apart) \
                    and before.text[-1:].isalnum() and p.text[:1].isalnum():
                out.append(" ")
            out.append(p.text)
        before = p
    text = "".join(out)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?([,;])", r"\1", text)
    text = re.sub(r"(?<=\d), (?=\d{3}(?!\d))", ",", text)     # 48,271 is one number, not a list
    text = re.sub(r"([(\[⌊⌈⟨⟦]) ", r"\1", text)
    text = re.sub(r" ([)\]⌋⌉⟩⟧])", r"\1", text)
    return "\n".join(line.strip() for line in text.split("\n"))
