"""Embedding gateway — Google gemini-embedding-001 wrapper."""

from __future__ import annotations

import logging
import threading
import time

from google import genai
from google.genai import types

from backend.config import EMBEDDING_TIMEOUT_SECONDS, GEMINI_API_KEY

logger = logging.getLogger(__name__)


WRITE_UNAVAILABLE = "Память временно недоступна: не отвечает сервис эмбеддингов. Попробуйте позже."
SEARCH_UNAVAILABLE = ("Поиск по памяти временно недоступен: не отвечает сервис эмбеддингов. "
                      "Это не значит, что информации нет. Попробуйте позже.")


class MemoryUnavailableError(Exception):
    """Memory cannot be written or searched while the embedding service is down."""

    def __init__(self, message: str = WRITE_UNAVAILABLE):
        super().__init__(message)


class EmbeddingPausedError(Exception):
    """The embedding service failed a moment ago and is not called again yet."""


def embed_or_none(embed, text: str, what: str) -> list[float] | None:
    """Embedding for a read. On failure the caller goes on without vector search."""
    try:
        return embed.embed_one(text)
    except Exception as e:
        logger.warning("Embeddings unavailable, %s works without vector search: %s: %s",
                       what, type(e).__name__, e)
        return None


def embed_for_write(embed, text: str) -> list[float]:
    """Embedding for a write. An entry without one would never be found, so the write is refused."""
    try:
        return embed.embed_one(text)
    except Exception as e:
        logger.warning("Embeddings unavailable, memory write refused: %s: %s", type(e).__name__, e)
        raise MemoryUnavailableError from e


class EmbeddingGateway:

    def __init__(self, model: str = "gemini-embedding-001", dimensions: int = 256,
                 timeout_seconds: float = EMBEDDING_TIMEOUT_SECONDS, pause_seconds: float = 60):
        self._model = model
        self._dimensions = dimensions
        self._timeout_ms = int(timeout_seconds * 1000)
        self._pause_seconds = pause_seconds
        self._paused_until = 0.0  # time.monotonic() until which the service is not called
        self._client: genai.Client | None = None
        self._client_lock = threading.Lock()

    def _get_client(self) -> genai.Client:
        """One client for the process, created on first use: startup needs no API key."""
        with self._client_lock:
            if self._client is None:
                self._client = genai.Client(
                    api_key=GEMINI_API_KEY,
                    http_options=types.HttpOptions(timeout=self._timeout_ms),
                )
            return self._client

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """After a failure the service is left alone for a while: every message would wait for the timeout."""
        left = self._paused_until - time.monotonic()
        if left > 0:
            raise EmbeddingPausedError(f"embedding service failed recently, next attempt in {left:.0f}s")
        try:
            response = self._get_client().models.embed_content(
                model=self._model,
                contents=texts,
                config=types.EmbedContentConfig(output_dimensionality=self._dimensions),
            )
        except Exception:
            self._paused_until = time.monotonic() + self._pause_seconds
            raise
        return [e.values for e in response.embeddings]

    def embed_one(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]
