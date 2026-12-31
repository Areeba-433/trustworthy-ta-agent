"""The search index: ChromaDB on this machine, one collection per course, so a search never sees another course.

    add_document(chunked, embedder)            -> each chunk's text and vector stored under its chunk_id
    search(course_id, question, embedder, k)   -> the k chunks closest in meaning, with their citations

A chunk is embedded again only when what gets embedded changed (its fingerprint: model + heading path + text), so
uploading the same file twice, or a file whose chunker changed a few chunks, costs only the new chunks.
"""
import hashlib
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.core.config import settings
from app.ingestion.contract import Chunk, ChunkedDocument, embedding_text
from app.retrieval.citations import citation
from app.retrieval.embedder import Embedder

_BATCH = 64     # chunks per embed-and-store round, so a long book shows progress and never holds every vector


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    resource_id: str
    title: str          # the file's title: the first entry of the heading path
    heading: str        # the rest of the heading path, e.g. "Chapter 7 > Pointers"
    cite: str           # 'p. 12', 'slide 3', 'lines 10-24' (citations.citation)
    text: str           # what the student sees and the model reads
    distance: float     # how far from the question: smaller is closer


@dataclass(frozen=True)
class IndexReport:
    embedded: int       # new or changed chunks, embedded now
    kept: int           # unchanged since the last run: not embedded again
    removed: int        # chunks of an earlier version of the file that no longer exist
    seconds: float      # embedding and storing, measured


def collection_name(course_id: str) -> str:
    """'course-<id>': ChromaDB allows letters, digits, '-', '_' and '.', and a name must end in a letter or digit."""
    return ("course-" + re.sub(r"[^A-Za-z0-9_-]+", "-", course_id))[:63].rstrip("-_")


@lru_cache(maxsize=1)
def _client():
    import chromadb         # only when the index is used
    from chromadb.config import Settings
    # ChromaDB sends anonymous usage counts unless told not to: off, so nothing at all leaves the machine
    return chromadb.PersistentClient(path=str(Path(settings.CHROMA_DIR)),
                                     settings=Settings(anonymized_telemetry=False))


def _collection(course_id: str, client=None):
    return (client or _client()).get_or_create_collection(collection_name(course_id),
                                                          metadata={"hnsw:space": "cosine"})


def add_document(chunked: ChunkedDocument, embedder: Embedder, client=None) -> IndexReport:
    """Store every chunk of one file in its course's collection; the file's chunks from an earlier run that no
    longer exist are deleted, so a re-uploaded file never leaves old text behind."""
    collection = _collection(chunked.course_id, client)
    texts = {c.chunk_id: embedding_text(c) for c in chunked.chunks}
    prints = {cid: _fingerprint(embedder.name, text) for cid, text in texts.items()}
    stored = collection.get(where={"resource_id": chunked.resource_id}, include=["metadatas"])
    before = {cid: (meta or {}).get("fingerprint", "")
              for cid, meta in zip(stored["ids"], stored["metadatas"], strict=True)}
    gone = [cid for cid in before if cid not in prints]
    todo = [c for c in chunked.chunks if before.get(c.chunk_id) != prints[c.chunk_id]]
    start = time.perf_counter()
    if gone:
        collection.delete(ids=gone)
    for i in range(0, len(todo), _BATCH):
        batch = todo[i:i + _BATCH]
        collection.upsert(ids=[c.chunk_id for c in batch],
                          embeddings=embedder.embed([texts[c.chunk_id] for c in batch]),
                          documents=[c.text for c in batch],
                          metadatas=[_metadata(chunked, c, prints[c.chunk_id]) for c in batch])
    return IndexReport(len(todo), len(chunked.chunks) - len(todo), len(gone), time.perf_counter() - start)


def search(course_id: str, question: str, embedder: Embedder, k: int = 5, resource_id: str | None = None,
           client=None, resource_ids: list[str] | None = None) -> list[Hit]:
    """The k chunks of the course closest to the question; only one file's (resource_id) or a few files'
    (resource_ids) when given."""
    collection = _collection(course_id, client)
    if collection.count() == 0:
        return []
    files = list(dict.fromkeys(resource_ids or ([resource_id] if resource_id else [])))
    where = None if not files else {"resource_id": files[0]} if len(files) == 1 else {"resource_id": {"$in": files}}
    found = collection.query(query_embeddings=embedder.embed([question]), n_results=k, where=where,
                             include=["documents", "metadatas", "distances"])
    return [Hit(chunk_id=cid, resource_id=meta["resource_id"], title=meta["title"], heading=meta["heading"],
                cite=meta["cite"], text=text, distance=float(distance))
            for cid, text, meta, distance in zip(found["ids"][0], found["documents"][0], found["metadatas"][0],
                                                 found["distances"][0], strict=True)]


def remove_document(course_id: str, resource_id: str, client=None) -> int:
    """Delete one file's chunks from its course's collection (when the teacher deletes the file); how many went.
    Never creates a collection, and a course with nothing indexed is not an error."""
    try:
        collection = (client or _client()).get_collection(collection_name(course_id))
    except Exception:           # no such collection: nothing of this course was ever indexed
        return 0
    ids = collection.get(where={"resource_id": resource_id}, include=[])["ids"]
    if ids:
        collection.delete(ids=ids)
    return len(ids)


def _metadata(chunked: ChunkedDocument, chunk: Chunk, fingerprint: str) -> dict:
    """Only strings and numbers: ChromaDB keeps no lists or None in metadata."""
    return {"resource_id": chunked.resource_id, "course_id": chunked.course_id, "source_type": chunked.source_type,
            "title": chunked.title, "heading": " > ".join(chunk.heading_path[1:]), "cite": citation(chunk),
            "seq": chunk.seq, "chunker": chunked.chunker, "fingerprint": fingerprint}


def _fingerprint(model: str, text: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()
