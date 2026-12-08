"""Provide a bounded process-local LRU/TTL cache for query embeddings."""

from collections import OrderedDict
from time import monotonic


class QueryEmbeddingLRU:
    """Cache dense query vectors by exact text, model, and dimensions."""

    def __init__(self, *, max_size: int, ttl_seconds: int) -> None:
        """Retain capacity and lifetime without opening external resources."""
        self._max_size = max_size
        self._ttl_seconds = ttl_seconds
        self._values: OrderedDict[tuple[str, str, int], tuple[float, tuple[float, ...]]] = (
            OrderedDict()
        )

    def get(
        self,
        text: str,
        *,
        model: str,
        dimensions: int,
    ) -> tuple[float, ...] | None:
        """Return a cached vector when present and not expired."""
        key = (text, model, dimensions)
        item = self._values.get(key)
        if item is None:
            return None
        created_at, vector = item
        if monotonic() - created_at > self._ttl_seconds:
            del self._values[key]
            return None
        self._values.move_to_end(key)
        return vector

    def put(
        self,
        text: str,
        vector: tuple[float, ...],
        *,
        model: str,
        dimensions: int,
    ) -> None:
        """Insert or refresh one query vector under the configured capacity."""
        key = (text, model, dimensions)
        self._values[key] = (monotonic(), vector)
        self._values.move_to_end(key)
        while len(self._values) > self._max_size:
            self._values.popitem(last=False)
