"""MathpixReader: reads one formula picture with Mathpix (a cloud OCR service for math) and returns its LaTeX.

Experiment 1b (PDF testing log): on DataStructures.pdf, Mathpix read every display formula right (15 of 15) and the
local fix only the ones without stacked parts. The team and the supervisor chose it for display formulas. Only
pictures of single formulas are sent (pdf_formulas cuts them out of the page), never the book itself.

- privacy: improve_mathpix is false on every request, so Mathpix does not keep the picture to train on.
- keys: MATHPIX_APP_ID and MATHPIX_APP_KEY, from .env only. FORMULA_OCR=mathpix turns the reader on; it is off by
  default, so nobody without keys sees a change.
- cost: about $0.002 a picture (Mathpix's price list, Dec 2026). pdf_formulas keeps every answer, so a book is
  paid for once.

Endpoint, fields and errors: https://docs.mathpix.com/reference/post-v3-text and .../reference/error-handling.
"""
import base64
import logging
import re

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)

API = "https://api.mathpix.com/v3/text"
_TIMEOUT = 30.0                      # seconds for one picture
_STOP = {"http_unauthorized", "unauthorized_token_request", "account_disabled", "expired_license",
         "http_max_requests"}        # error ids after which no other picture can be read either


class FormulaReadError(Exception):
    """This picture was not read. The next one may be."""


class ReaderUnavailable(FormulaReadError):
    """No picture can be read now: the key was refused or the month's quota is used up."""


class NotAFormula(FormulaReadError):
    """The picture holds words, not one formula (a sentence Docling called code)."""


class MathpixReader:
    name = "mathpix"

    def __init__(self, app_id: str, app_key: str, client: httpx.Client | None = None):
        self._headers = {"app_id": app_id, "app_key": app_key}
        self._client = client or httpx.Client(timeout=_TIMEOUT)

    def read(self, png: bytes) -> str:
        """The LaTeX of the one formula in the picture."""
        body = {"src": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
                "formats": ["text", "latex_styled"],
                "metadata": {"improve_mathpix": False}}
        try:
            response = self._client.post(API, headers=self._headers, json=body)
        except httpx.HTTPError as error:
            raise FormulaReadError(f"no answer from Mathpix: {type(error).__name__}") from error
        if response.status_code in (401, 429):
            raise ReaderUnavailable(f"Mathpix refused the request (HTTP {response.status_code})")
        if response.status_code >= 400:
            raise FormulaReadError(f"Mathpix answered HTTP {response.status_code}")
        try:
            data = response.json()
        except ValueError as error:
            raise FormulaReadError("Mathpix's answer was not JSON") from error
        if not isinstance(data, dict):
            raise FormulaReadError("Mathpix's answer was not a JSON object")
        if data.get("error"):
            error_id = (data.get("error_info") or {}).get("id", "")
            kind = ReaderUnavailable if error_id in _STOP else FormulaReadError
            raise kind(f"Mathpix: {error_id or data['error']}")
        latex = data.get("latex_styled") or _one_formula(str(data.get("text") or ""))
        if not isinstance(latex, str) or not latex.strip():
            raise NotAFormula("Mathpix found no single formula in the picture")
        return latex


def formula_reader() -> MathpixReader | None:
    """The reader the settings ask for, or None: formulas then keep the PDF's own text."""
    if settings.FORMULA_OCR.strip().lower() != "mathpix":
        return None
    if not (settings.MATHPIX_APP_ID and settings.MATHPIX_APP_KEY):
        logger.warning("FORMULA_OCR is mathpix but MATHPIX_APP_ID or MATHPIX_APP_KEY is empty: formulas not read")
        return None
    return MathpixReader(settings.MATHPIX_APP_ID, settings.MATHPIX_APP_KEY)


def _one_formula(text: str) -> str:
    """Mathpix leaves out latex_styled when the picture is not one single-line equation: then its text is the formula
    between \\[ and \\] (or \\( and \\)), or one such block per row (page 223's four congruences), which become the
    rows of one formula. Anything else around them means words too."""
    rows, rest = [], text
    for left, right in (("\\[", "\\]"), ("\\(", "\\)"), ("$$", "$$")):
        pattern = re.escape(left) + r"(.+?)" + re.escape(right)
        found = re.findall(pattern, rest, re.S)
        if found:
            rows += [row.strip() for row in found]
            rest = re.sub(pattern, "", rest, flags=re.S)
    if not rows or rest.strip() or not all(rows):
        return ""
    return rows[0] if len(rows) == 1 else "\\begin{gathered}" + " \\\\ ".join(rows) + "\\end{gathered}"
