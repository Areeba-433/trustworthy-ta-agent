"""Stand-ins for bge-m3 and ChromaDB, shared by the retrieval and quiz tests: fast, no downloads."""
import hashlib
import math

from app.ingestion.contract import ChunkedDocument

TEXTS = ("a pointer stores the address of a variable", "a class bundles data and functions",
         "recursion is a function calling itself")


class FakeEmbedder:
    """Words hashed into 1024 numbers, scaled to length 1: texts sharing words come out close."""
    name = "fake-words"

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            v = [0.0] * 1024
            for word in text.lower().split():
                v[int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % 1024] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vectors.append([x / norm for x in v])
        return vectors

    @property
    def embedded(self):
        return sum(len(call) for call in self.calls)


class FakeCollection:
    """The few ChromaDB calls index.py makes, with ChromaDB's result shapes."""

    def __init__(self):
        self.rows = {}          # id -> (vector, document, metadata)

    def get(self, where, include):
        ids = [i for i, (_, _, m) in self.rows.items() if _matches(m, where)]
        return {"ids": ids, "metadatas": [self.rows[i][2] for i in ids]}

    def delete(self, ids):
        for i in ids:
            del self.rows[i]

    def upsert(self, ids, embeddings, documents, metadatas):
        assert all(isinstance(v, (str, int, float)) for m in metadatas for v in m.values())   # Chroma's rule
        for i, e, d, m in zip(ids, embeddings, documents, metadatas, strict=True):
            self.rows[i] = (e, d, m)

    def count(self):
        return len(self.rows)

    def query(self, query_embeddings, n_results, where, include):
        q = query_embeddings[0]
        rows = [(i, r) for i, r in self.rows.items() if not where or _matches(r[2], where)]
        rows.sort(key=lambda item: 1 - sum(a * b for a, b in zip(q, item[1][0])))
        rows = rows[:n_results]
        return {"ids": [[i for i, _ in rows]], "documents": [[r[1] for _, r in rows]],
                "metadatas": [[r[2] for _, r in rows]],
                "distances": [[1 - sum(a * b for a, b in zip(q, r[0])) for _, r in rows]]}


class FakeClient:
    def __init__(self):
        self.collections = {}

    def get_or_create_collection(self, name, metadata=None):
        return self.collections.setdefault(name, FakeCollection())

    def get_collection(self, name):
        if name not in self.collections:
            raise ValueError(f"Collection {name} does not exist")       # what ChromaDB does
        return self.collections[name]


def _matches(meta, where):
    """ChromaDB's where: {"key": value} or {"key": {"$in": [values]}}."""
    return all(meta.get(k) in v["$in"] if isinstance(v, dict) else meta.get(k) == v for k, v in where.items())


def document(texts=TEXTS, resource_id="r1", course_id="c1", title="OOP Book"):
    chunks = [{"seq": i, "chunk_id": f"{resource_id}:{i}", "text": text, "heading_path": [title, f"Chapter {i + 1}"],
               "loc": {"page": i + 1}, "kinds": ["paragraph"], "block_seqs": [i], "token_count": len(text.split())}
              for i, text in enumerate(texts)]
    return ChunkedDocument(resource_id=resource_id, course_id=course_id, source_type="pdf", title=title,
                           chunker="pdf-sections/4", chunks=chunks)
