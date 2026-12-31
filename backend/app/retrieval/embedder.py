"""bge-m3 embeddings on this machine: the model every chunk's token_count is measured for (chunking/tokens.py).

Counting and embedding use the same model at the same fixed commit, so a chunk of 512 tokens is 512 tokens to
the embedder too, and nothing is cut off. The model (about 2.3 GB) is downloaded once into the Hugging Face cache.
"""
import threading
from collections.abc import Sequence
from functools import lru_cache
from typing import Protocol

from app.ingestion.chunking.tokens import TOKENIZER_MODEL, TOKENIZER_REVISION

EMBEDDING_MODEL = TOKENIZER_MODEL
EMBEDDING_REVISION = TOKENIZER_REVISION     # change both only together, in tokens.py
BATCH_SIZE = 8                              # texts per forward pass: small enough for a laptop's memory


class Embedder(Protocol):
    name: str               # goes into each stored chunk's fingerprint: another model means embedding again

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class BgeM3:
    name = f"{EMBEDDING_MODEL}@{EMBEDDING_REVISION[:7]}"

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()      # the server embeds from background threads: one at a time

    def _load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer     # heavy: only once something is embedded
            self._model = SentenceTransformer(EMBEDDING_MODEL, revision=EMBEDDING_REVISION)
        return self._model

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, scaled to length 1, so the closest chunks are the ones most alike in meaning."""
        if not texts:
            return []
        with self._lock:
            vectors = self._load().encode(list(texts), batch_size=BATCH_SIZE, normalize_embeddings=True,
                                          show_progress_bar=len(texts) > BATCH_SIZE)
        return vectors.tolist()


@lru_cache(maxsize=1)
def get_embedder() -> BgeM3:
    """One model per process: loading it takes a while and a lot of memory."""
    return BgeM3()
