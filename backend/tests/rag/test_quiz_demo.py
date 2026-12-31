"""scripts/quiz_demo.py from start to end, with stand-ins for bge-m3, ChromaDB and Ollama (no downloads, no server)."""
import csv
import json

import httpx
import pytest

from app.core.config import settings
from app.generation import llm
from app.ingestion.storage import chunks_path
from scripts import quiz_demo
from rag_fakes import FakeClient, FakeEmbedder, document


@pytest.fixture
def demo(tmp_path, monkeypatch):
    """A file whose chunks.json ingest_check already wrote, and an Ollama stand-in that writes one good question."""
    monkeypatch.setattr(settings, "INGESTION_DATA_DIR", str(tmp_path / "data" / "ingestion"))
    book = tmp_path / "OOP Book.pdf"
    book.write_bytes(b"%PDF-1.4 not read: chunks.json is used")
    chunks_path("check_OOP-Book").write_text(document(resource_id="check_OOP-Book", course_id="check")
                                             .model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(quiz_demo, "get_embedder", FakeEmbedder)
    client = FakeClient()
    monkeypatch.setattr(quiz_demo.index, "_client", lambda: client)
    sent = []

    def ollama(request):
        sent.append(json.loads(request.content))
        question = {"question": "What does a pointer store?", "answer": "A", "sources": [1],
                    "options": ["The address of a variable", "A class", "A loop", "A file"],
                    "explanation": "A pointer stores the address of a variable."}
        return httpx.Response(200, json={"model": "qwen3.5:4b", "prompt_eval_count": 600, "eval_count": 90,
                                         "message": {"content": json.dumps({"questions": [question]})}})

    real = llm.Ollama
    monkeypatch.setattr(quiz_demo, "Ollama", lambda: real("qwen3.5:4b", "http://ollama", 8192, False,
                                                          transport=httpx.MockTransport(ollama)))
    return book, client, sent, tmp_path / "data" / "generation"


def test_the_demo_indexes_the_chunks_asks_the_model_and_saves_a_checked_quiz(demo, capsys):
    book, _, sent, out = demo
    assert quiz_demo.main([str(book), "--topic", "pointer address", "-n", "1"]) == 0
    printed = capsys.readouterr().out
    assert "3 chunks (pdf-sections/4), from ingest_check's last run" in printed
    assert "index: 3 embedded, 0 unchanged, 0 removed" in printed
    assert "1. What does a pointer store?" in printed and "Sources: p. 1 (Chapter 1)" in printed
    assert "Quiz: pointer address (1 questions kept, 0 dropped)" in printed
    assert "Topic: pointer address" in sent[0]["messages"][1]["content"]
    [saved] = (out / "check_OOP-Book").glob("quiz-pointer-address-*.json")
    quiz = json.loads(saved.read_text(encoding="utf-8"))
    assert quiz["questions"][0]["sources"][0]["cite"] == "p. 1" and quiz["model"] == "qwen3.5:4b"
    with (out / "quiz_runs_v2.csv").open(encoding="utf-8-sig") as f:
        [row] = list(csv.DictReader(f))
    assert (row["kept"], row["embedded"], row["prompt_tokens"], row["llm_calls"]) == ("1", "3", "600", "1")


def test_a_second_run_embeds_nothing_again(demo, capsys):
    book, *_ = demo
    quiz_demo.main([str(book), "--topic", "pointer address", "-n", "1"])
    quiz_demo.main([str(book), "--topic", "pointer address", "-n", "1"])
    assert "index: 0 embedded, 3 unchanged, 0 removed" in capsys.readouterr().out


def test_ollama_not_running_ends_the_demo_with_a_plain_message(demo, capsys, monkeypatch):
    book, *_ = demo

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(quiz_demo, "Ollama", lambda: llm.Ollama("m", "http://ollama", 4096, False,
                                                                transport=httpx.MockTransport(refuse)))
    assert quiz_demo.main([str(book), "--topic", "pointers"]) == 1
    assert "could not ask the model: Ollama is not running" in capsys.readouterr().out
