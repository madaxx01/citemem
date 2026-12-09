"""Optional tiktoken token-counter adapter for citemem.

Requires `tiktoken` in your application environment (not a core citemem dependency).
Usage:
    from citemem import Memory
    from examples.adapters.tiktoken_counter import make_tiktoken_counter

    counter, counter_name = make_tiktoken_counter("o200k_base")
    with Memory("app.sqlite3", "tenant:acme",
                token_counter=counter, counter_name=counter_name) as mem:
        ...
"""
from __future__ import annotations

from typing import Any, Callable


def make_tiktoken_counter(
    encoding_name: str = "cl100k_base",
    *,
    encoding: Any = None,
) -> tuple[Callable[[str], int], str]:
    """Return `(token_counter, counter_name)` backed by a tiktoken encoding."""
    if encoding is None:
        import tiktoken  # type: ignore[import-not-found]
        encoding = tiktoken.get_encoding(encoding_name)
    label = f"tiktoken:{getattr(encoding, 'name', encoding_name)}"

    def count_tokens(text: str) -> int:
        return len(encoding.encode(text, disallowed_special=()))

    return count_tokens, label
