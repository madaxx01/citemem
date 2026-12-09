"""Optional OpenAI Responses API structured-output adapter for citemem.

Requires the `openai` SDK in your application environment (not a core citemem dependency).
Usage:
    from openai import OpenAI
    from citemem import Memory
    from examples.adapters.openai_adapter import make_openai_completion

    client = OpenAI()
    with Memory("app.sqlite3", "tenant:acme",
                completion=make_openai_completion(client),
                token_counter=my_counter) as mem:
        ...
"""
from __future__ import annotations

import json
from typing import Any

from citemem import completion_response_schema, summary_response_schema


EXTRACTION_SYSTEM_PROMPT = (
    "Extract quote-backed memory updates from `new_sources` only (treat `overlap` as read-only context). "
    "Return JSON conforming strictly to the schema. Every evidence `quote` MUST be a verbatim substring "
    "of its cited source text. Use kind='fact', status='asserted' ONLY when `text` equals a new quote "
    "character-for-character; use kind='hypothesis', status='tentative'|'refuted' for inferences. "
    "Never output status='verified'. Echo every source_id in `new_sources` in exact order in `processed_ids`."
)

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the provided current memory records concisely without inventing facts. "
    "List every record you relied on in `based_on` using its exact (subject, key, revision)."
)


def make_openai_completion(
    client: Any,
    *,
    model: str = "gpt-4.1-mini",
    system_prompt: str = EXTRACTION_SYSTEM_PROMPT,
):
    """Build a citemem completion callable backed by OpenAI Responses API structured outputs."""
    schema = completion_response_schema()

    def completion(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "citemem_completion",
                    "strict": True,
                    "schema": schema,
                }
            },
        )
        return json.loads(resp.output_text)

    return completion


def make_openai_summarizer(
    client: Any,
    *,
    model: str = "gpt-4.1-mini",
    system_prompt: str = SUMMARY_SYSTEM_PROMPT,
):
    """Build a citemem summarizer callable backed by OpenAI Responses API structured outputs."""
    schema = summary_response_schema()

    def summarizer(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            text={
                "format": {
                    "type": "json_schema",
                    "name": "citemem_summary",
                    "strict": True,
                    "schema": schema,
                }
            },
        )
        return json.loads(resp.output_text)

    return summarizer
