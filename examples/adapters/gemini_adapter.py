"""Optional Google Gemini (`google-genai`) structured-output adapter for citemem.

Requires `google-genai` in your application environment (not a core citemem dependency).
Usage:
    from google import genai
    from citemem import Memory
    from examples.adapters.gemini_adapter import make_gemini_completion

    client = genai.Client()
    with Memory("app.sqlite3", "tenant:acme",
                completion=make_gemini_completion(client),
                token_counter=my_counter) as mem:
        ...
"""
from __future__ import annotations

import json
from typing import Any

from citemem import completion_response_schema, summary_response_schema


EXTRACTION_SYSTEM_PROMPT = (
    "Extract quote-backed memory updates from `new_sources` only (treat `overlap` as read-only context). "
    "Return valid JSON matching the provided schema. Every evidence `quote` MUST be an exact substring of "
    "the cited source text. Use kind='fact', status='asserted' ONLY when `text` equals a new quote "
    "character-for-character. Never output status='verified'."
)

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the provided current memory records concisely without inventing facts. "
    "Cite every source record in `based_on` using its exact (subject, key, revision)."
)


def make_gemini_completion(
    client: Any,
    *,
    model: str = "gemini-2.5-flash",
    system_prompt: str = EXTRACTION_SYSTEM_PROMPT,
):
    """Build a citemem completion callable backed by Google GenAI JSON schema output."""
    schema = completion_response_schema()

    def completion(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.models.generate_content(
            model=model,
            contents=json.dumps(request, ensure_ascii=False),
            config={
                "system_instruction": system_prompt,
                "response_mime_type": "application/json",
                "response_json_schema": schema,
            },
        )
        return json.loads(resp.text)

    return completion


def make_gemini_summarizer(
    client: Any,
    *,
    model: str = "gemini-2.5-flash",
    system_prompt: str = SUMMARY_SYSTEM_PROMPT,
):
    """Build a citemem summarizer callable backed by Google GenAI JSON schema output."""
    schema = summary_response_schema()

    def summarizer(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.models.generate_content(
            model=model,
            contents=json.dumps(request, ensure_ascii=False),
            config={
                "system_instruction": system_prompt,
                "response_mime_type": "application/json",
                "response_json_schema": schema,
            },
        )
        return json.loads(resp.text)

    return summarizer
