"""MathpixReader against a stand-in for Mathpix (httpx.MockTransport): nothing leaves the machine, no key needed."""
import base64
import json

import httpx
import pytest

from app.ingestion import mathpix
from app.ingestion.mathpix import FormulaReadError, MathpixReader, NotAFormula, ReaderUnavailable

PNG = b"\x89PNG\r\n\x1a\n not really a picture"


def _reader(answer, status: int = 200, seen: list | None = None) -> MathpixReader:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(status, json=answer)
    return MathpixReader("test-id", "test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))


def test_the_picture_goes_as_a_data_uri_with_the_keys_and_mathpix_may_not_keep_it():
    seen = []
    assert _reader({"latex_styled": "N^{2}", "text": "\\( N^{2} \\)"}, seen=seen).read(PNG) == "N^{2}"
    request = seen[0]
    body = json.loads(request.content)
    assert str(request.url) == mathpix.API
    assert (request.headers["app_id"], request.headers["app_key"]) == ("test-id", "test-key")
    assert body["src"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert body["metadata"] == {"improve_mathpix": False}


def test_a_formula_of_two_rows_comes_from_the_text_between_display_marks():
    answer = {"text": "\\[\n\\begin{aligned} a & =b \\\\ & =c \\end{aligned}\n\\]"}
    assert _reader(answer).read(PNG) == "\\begin{aligned} a & =b \\\\ & =c \\end{aligned}"


def test_one_display_block_per_row_becomes_one_formula_of_rows():
    answer = {"text": "\\[\na=b\n\\]\n\\[\nc=d\n\\]"}
    assert _reader(answer).read(PNG) == "\\begin{gathered}a=b \\\\ c=d\\end{gathered}"


def test_words_around_the_formula_mean_it_was_not_one_formula():
    with pytest.raises(NotAFormula):
        _reader({"text": "Let \\( x \\) be the sum."}).read(PNG)


def test_an_error_in_the_answer_skips_this_picture_only():
    with pytest.raises(FormulaReadError) as caught:
        _reader({"error": "Image has no content", "error_info": {"id": "image_no_content"}}).read(PNG)
    assert not isinstance(caught.value, ReaderUnavailable)


@pytest.mark.parametrize("answer, status", [({"error": "Unauthorized", "error_info": {"id": "http_unauthorized"}}, 401),
                                            ({"error": "Too many", "error_info": {"id": "http_max_requests"}}, 200)])
def test_a_refused_key_or_a_used_up_quota_stops_every_picture(answer, status):
    with pytest.raises(ReaderUnavailable):
        _reader(answer, status).read(PNG)


def test_no_answer_skips_this_picture_only():
    with pytest.raises(FormulaReadError) as caught:
        _reader(httpx.ConnectTimeout("too slow")).read(PNG)
    assert not isinstance(caught.value, ReaderUnavailable)


def test_the_reader_is_off_unless_the_settings_turn_it_on_with_both_keys(monkeypatch):
    monkeypatch.setattr(mathpix.settings, "FORMULA_OCR", "off")
    monkeypatch.setattr(mathpix.settings, "MATHPIX_APP_ID", "test-id")
    monkeypatch.setattr(mathpix.settings, "MATHPIX_APP_KEY", "test-key")
    assert mathpix.formula_reader() is None
    monkeypatch.setattr(mathpix.settings, "FORMULA_OCR", "mathpix")
    assert isinstance(mathpix.formula_reader(), MathpixReader)
    monkeypatch.setattr(mathpix.settings, "MATHPIX_APP_KEY", "")
    assert mathpix.formula_reader() is None
