"""Zero-dependency Ollama structured-output adapter for citemem (stdlib urllib only).

Works with any local or LAN Ollama server (e.g. Qwen4-35B-A3B, Gemma 4, Llama 3/4)
with automatic single-retry validation self-repair via `citemem.with_repair`.

Usage:
    from citemem import Memory
    from examples.adapters.ollama_adapter import make_ollama_completion, make_ollama_summarizer

    with Memory(
        "app.sqlite3",
        "tenant:local",
        completion=make_ollama_completion(model="qwen4-35b-a3b-abliterated"),
        summarizer=make_ollama_summarizer(model="qwen4-35b-a3b-abliterated"),
        token_counter=len,
    ) as mem:
        ...
"""
from __future__ import annotations

import json
from typing import Any
import urllib.error
import urllib.request

from citemem import (
    CompletionFn,
    SummarizerFn,
    completion_response_schema,
    summary_response_schema,
    with_repair,
)

EXTRACTION_SYSTEM_PROMPT = (
    "Extract quote-backed memory updates from `new_sources` only (treat `overlap` as read-only context). "
    "Return JSON conforming strictly to the schema. Every evidence `quote` MUST be a verbatim substring "
    "of its cited source text. Use kind='fact', status='asserted' ONLY when `text` equals a new quote "
    "character-for-character and source origin is 'user' or 'tool'; use kind='hypothesis', "
    "status='tentative'|'refuted' for inferences or persona origins. Never output status='verified'. "
    "Echo every source_id in `new_sources` in exact order in `processed_ids`."
)

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the provided current memory records concisely without inventing facts. "
    "Return JSON with complete=true, text, and based_on listing every relied-on record's "
    "exact (subject, key, revision)."
)


def _ollama_chat_json(
    *,
    base_url: str,
    model: str,
    messages: list[dict[str, str]],
    schema: dict[str, Any],
    think: bool = False,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    endpoint = base_url.rstrip("/") + "/api/chat"
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "format": schema,
        "think": think,
        "options": {"temperature": 0.0},
    }
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
    content = body.get("message", {}).get("content", "").strip()
    if "</think>" in content:
        content = content.split("</think>", 1)[1].strip()
    return json.loads(content)


def make_ollama_completion(
    *,
    model: str = "qwen4-35b-a3b-abliterated",
    base_url: str = "http://127.0.0.1:11434",
    system_prompt: str = EXTRACTION_SYSTEM_PROMPT,
    think: bool = False,
    max_retries: int = 1,
    timeout_s: float = 120.0,
) -> CompletionFn:
    """Build a citemem completion callable backed by Ollama's structured `/api/chat` API."""
    schema = completion_response_schema()

    def _base(request: dict[str, Any]) -> dict[str, Any]:
        return _ollama_chat_json(
            base_url=base_url,
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            schema=schema,
            think=think,
            timeout_s=timeout_s,
        )

    if max_retries <= 0:
        return _base

    def _repair(request: dict[str, Any], bad_answer: Any, error_msg: str) -> dict[str, Any]:
        return _ollama_chat_json(
            base_url=base_url,
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
                {"role": "assistant", "content": json.dumps(bad_answer, ensure_ascii=False)},
                {
                    "role": "user",
                    "content": (
                        f"Your previous JSON failed citemem validation: {error_msg}\n"
                        "Fix the violation while keeping exact verbatim quotes and return ONLY valid JSON."
                    ),
                },
            ],
            schema=schema,
            think=think,
            timeout_s=timeout_s,
        )

    return with_repair(_base, _repair, max_retries=max_retries)


def make_ollama_summarizer(
    *,
    model: str = "qwen4-35b-a3b-abliterated",
    base_url: str = "http://127.0.0.1:11434",
    system_prompt: str = SUMMARY_SYSTEM_PROMPT,
    think: bool = False,
    timeout_s: float = 120.0,
) -> SummarizerFn:
    """Build a citemem summarizer callable backed by Ollama's structured `/api/chat` API."""
    schema = summary_response_schema()

    def summarizer(request: dict[str, Any]) -> dict[str, Any]:
        return _ollama_chat_json(
            base_url=base_url,
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            schema=schema,
            think=think,
            timeout_s=timeout_s,
        )

    return summarizer
