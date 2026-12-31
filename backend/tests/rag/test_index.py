"""The search index: what gets embedded, what is skipped, and that a search stays inside its course and file.

A stand-in for ChromaDB keeps these tests fast and free of downloads; the last test runs the real ChromaDB (when it
is installed) so the calls into it are checked too. The embedder is a stand-in everywhere: bge-m3 is 2.3 GB.
"""
import pytest

from app.ingestion.chunking.tokens import TOKENIZER_MODEL, TOKENIZER_REVISION
from app.retrieval import embedder, index
from rag_fakes import TEXTS, FakeClient, FakeEmbedder, document


def test_the_embedder_is_the_model_the_chunks_were_counted_for():
    assert (embedder.EMBEDDING_MODEL, embedder.EMBEDDING_REVISION) == (TOKENIZER_MODEL, TOKENIZER_REVISION)


def test_a_second_run_of_the_same_file_embeds_nothing_again():
    client, fake = FakeClient(), FakeEmbedder()
    first = index.add_document(document(TEXTS), fake, client)
    second = index.add_document(document(TEXTS), fake, client)
    assert (first.embedded, first.kept, first.removed) == (3, 0, 0)
    assert (second.embedded, second.kept, second.removed) == (0, 3, 0)
    assert fake.embedded == 3


def test_only_changed_chunks_are_embedded_and_chunks_that_no_longer_exist_are_removed():
    client, fake = FakeClient(), FakeEmbedder()
    index.add_document(document(TEXTS), fake, client)
    report = index.add_document(document([TEXTS[0], "a class has members and methods"]), fake, client)
    assert (report.embedded, report.kept, report.removed) == (1, 1, 1)
    stored = client.collections["course-c1"].rows
    assert sorted(stored) == ["r1:0", "r1:1"] and stored["r1:1"][1] == "a class has members and methods"


def test_what_is_embedded_has_the_heading_path_but_what_is_stored_is_the_text():
    client, fake = FakeClient(), FakeEmbedder()
    index.add_document(document(TEXTS[:1]), fake, client)
    assert fake.calls == [["OOP Book > Chapter 1\n" + TEXTS[0]]]
    _, stored_text, meta = client.collections["course-c1"].rows["r1:0"]
    assert stored_text == TEXTS[0]
    assert (meta["title"], meta["heading"], meta["cite"]) == ("OOP Book", "Chapter 1", "p. 1")
    assert meta["resource_id"] == "r1"


def test_search_finds_the_closest_chunk_with_its_citation():
    client, fake = FakeClient(), FakeEmbedder()
    index.add_document(document(TEXTS), fake, client)
    hits = index.search("c1", "the address stored in a pointer variable", fake, k=2, client=client)
    assert len(hits) == 2 and hits[0].chunk_id == "r1:0" and hits[0].cite == "p. 1"
    assert hits[0].text == TEXTS[0] and hits[0].distance <= hits[1].distance


def test_a_search_stays_inside_its_course_and_can_be_kept_to_one_file():
    client, fake = FakeClient(), FakeEmbedder()
    index.add_document(document(TEXTS, resource_id="r1", course_id="c1"), fake, client)
    index.add_document(document(["a pointer to a pointer"], resource_id="r2", course_id="c2"), fake, client)
    index.add_document(document(["pointer arithmetic moves a pointer"], resource_id="r3", course_id="c1"), fake, client)
    assert {h.resource_id for h in index.search("c1", "pointer", fake, k=10, client=client)} == {"r1", "r3"}
    assert {h.resource_id for h in index.search("c1", "pointer", fake, k=10, resource_id="r3", client=client)} == {"r3"}
    assert index.search("empty", "pointer", fake, client=client) == []


def test_a_search_can_be_kept_to_a_few_files():
    client, fake = FakeClient(), FakeEmbedder()
    for rid in ("r1", "r2", "r3"):
        index.add_document(document(["a pointer stores an address"], resource_id=rid), fake, client)
    hits = index.search("c1", "pointer", fake, k=10, resource_ids=["r1", "r3"], client=client)
    assert {h.resource_id for h in hits} == {"r1", "r3"}


def test_removing_a_file_deletes_only_its_chunks_and_never_creates_a_collection():
    client, fake = FakeClient(), FakeEmbedder()
    index.add_document(document(TEXTS, resource_id="r1"), fake, client)
    index.add_document(document(TEXTS[:1], resource_id="r2"), fake, client)
    assert index.remove_document("c1", "r1", client) == 3
    assert sorted(client.collections["course-c1"].rows) == ["r2:0"]
    assert index.remove_document("never-indexed", "r9", client) == 0
    assert "course-never-indexed" not in client.collections


def test_collection_names_are_safe_for_chromadb():
    assert index.collection_name("c1") == "course-c1"
    assert index.collection_name("OOP / Fall 2026!") == "course-OOP-Fall-2026"
    assert len(index.collection_name("x" * 100)) == 63


def test_the_real_chromadb_stores_and_finds_chunks(tmp_path):
    chromadb = pytest.importorskip("chromadb")
    from chromadb.config import Settings
    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"), settings=Settings(anonymized_telemetry=False))
    fake = FakeEmbedder()
    first = index.add_document(document(TEXTS), fake, client)
    again = index.add_document(document(TEXTS[:2]), fake, client)
    hits = index.search("c1", "the address stored in a pointer variable", fake, k=2, resource_id="r1", client=client)
    assert (first.embedded, again.kept, again.removed) == (3, 2, 1)
    assert (hits[0].chunk_id, hits[0].cite, hits[0].heading) == ("r1:0", "p. 1", "Chapter 1")
    index.add_document(document(TEXTS[:1], resource_id="r2"), fake, client)
    both = index.search("c1", "pointer", fake, k=10, resource_ids=["r1", "r2"], client=client)
    assert {h.resource_id for h in both} == {"r1", "r2"}
    assert index.remove_document("c1", "r1", client) == 2
    assert index.remove_document("nothing-here", "r1", client) == 0
