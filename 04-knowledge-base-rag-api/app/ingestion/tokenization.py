"""Provide a replaceable tokenizer boundary for chunk budgets."""

from functools import lru_cache
from typing import Protocol

import tiktoken
from tiktoken import Encoding


class Tokenizer(Protocol):
    """Expose only deterministic operations required by the chunker."""

    def count(self, text: str) -> int:
        """Return the encoded token count for text."""
        ...


@lru_cache(maxsize=4)
def _encoding(name: str) -> Encoding:
    """Reuse immutable tokenizer data without loading it per document."""
    return tiktoken.get_encoding(name)


class TiktokenTokenizer:
    """Count tokens with an explicitly named local tiktoken encoding."""

    def __init__(
        self,
        encoding_name: str = "o200k_base",
    ) -> None:
        """Resolve the encoding lazily through a bounded process cache."""
        self._encoding = _encoding(encoding_name)

    def count(self, text: str) -> int:
        """Count ordinary text without accepting provider-defined specials."""
        return len(
            self._encoding.encode(
                text,
                disallowed_special=(),
            )
        )
