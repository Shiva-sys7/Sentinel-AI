"""Text embeddings behind one small interface.

LocalEmbedder is the zero-dependency default: feature hashing over words, word pairs and
character n-grams. It captures *lexical* similarity ("conn pool" ~ "connection pool"), not
meaning. Point HttpEmbedder at a neural model when paraphrase matching matters.
"""

import hashlib
import itertools
import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from typing import Any, Protocol

import httpx
import numpy as np
from numpy.typing import NDArray

from app.config import Settings

Vector = NDArray[np.float32]

_WORD = re.compile(r"[a-z][a-z0-9]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "for",
        "from",
        "had",
        "has",
        "have",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "not",
        "of",
        "on",
        "or",
        "over",
        "our",
        "so",
        "than",
        "that",
        "the",
        "their",
        "then",
        "there",
        "these",
        "this",
        "to",
        "up",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "you",
        "your",
        "do",
        "does",
        "did",
        "how",
        "i",
        "my",
        "me",
        "us",
    ]
)


class Embedder(Protocol):
    name: str
    # Below this cosine, a match is treated as unrelated. Every model has its own scale.
    min_similarity: float

    async def embed(self, texts: list[str]) -> Vector: ...


def _stem(word: str) -> str:
    for suffix in ("ing", "ies", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


@lru_cache(maxsize=200_000)
def _slot(feature: str, dim: int) -> tuple[int, float]:
    # blake2 rather than hash(): Python salts hash() per process.
    h = int.from_bytes(hashlib.blake2b(feature.encode(), digest_size=8).digest(), "big")
    return h % dim, 1.0 if h >> 63 else -1.0


@lru_cache(maxsize=20_000)
def _embed_local(text: str, dim: int) -> Vector:
    words = [_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOP]
    weights: defaultdict[str, float] = defaultdict(float)
    for word, n in Counter(words).items():
        tf = 1 + math.log(n)
        weights[f"w:{word}"] += tf
        padded = f"^{word}$"
        grams = [padded[i : i + 4] for i in range(len(padded) - 3)]
        for gram in grams:
            weights[f"c:{gram}"] += 0.5 * tf / math.sqrt(len(grams))
    for a, b in itertools.pairwise(words):
        weights[f"b:{a}_{b}"] += 0.5
    vec = np.zeros(dim, dtype=np.float32)
    for feature, weight in weights.items():
        index, sign = _slot(feature, dim)
        vec[index] += sign * weight
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    vec.setflags(write=False)  # cached and shared
    return vec


class LocalEmbedder:
    min_similarity = 0.2  # chosen on the dev split; see docs/METRICS.md

    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.name = f"local-hash-{dim}"

    def embed_sync(self, texts: list[str]) -> Vector:
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        return np.stack([_embed_local(t, self.dim) for t in texts])

    async def embed(self, texts: list[str]) -> Vector:
        return self.embed_sync(texts)


class HttpEmbedder:
    """Client for any OpenAI-compatible /embeddings endpoint."""

    def __init__(
        self,
        url: str,
        model: str,
        api_key: str | None,
        client: httpx.AsyncClient | None = None,
        min_similarity: float = 0.4,
    ) -> None:
        self.min_similarity = min_similarity
        self.url, self.model, self.name = url, model, f"http-{model}"
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.AsyncClient(timeout=20)
        self._headers = headers

    async def embed(self, texts: list[str]) -> Vector:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        rows: list[Any] = []
        for i in range(0, len(texts), 96):
            response = await self._client.post(
                self.url,
                json={"model": self.model, "input": texts[i : i + 96]},
                headers=self._headers,
            )
            response.raise_for_status()
            # The API does not promise order, only an index.
            rows += [
                r["embedding"] for r in sorted(response.json()["data"], key=lambda r: r["index"])
            ]
        vectors = np.asarray(rows, dtype=np.float32)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        result: Vector = vectors / np.where(norms == 0, 1, norms)
        return result


def make_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "http":
        if not settings.embedding_url or not settings.embedding_model:
            raise ValueError("SENTINEL_EMBEDDING_URL and SENTINEL_EMBEDDING_MODEL are required")
        key = settings.embedding_api_key
        return HttpEmbedder(
            settings.embedding_url,
            settings.embedding_model,
            key.get_secret_value() if key else None,
            min_similarity=settings.embedding_min_similarity,
        )
    return LocalEmbedder()


def to_bytes(vector: Vector) -> bytes:
    return np.asarray(vector, dtype="<f4").tobytes()


def from_bytes(raw: bytes) -> Vector:
    return np.frombuffer(raw, dtype="<f4").astype(np.float32)
