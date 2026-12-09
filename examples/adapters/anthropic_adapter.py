"""Optional Anthropic Messages API structured-output adapter for citemem.

Uses forced tool use with citemem's strict JSON Schema so Claude returns a validated
dictionary matching citemem's contract. Requires the `anthropic` SDK in your app.
"""
from __future__ import annotations

import json
from typing import Any

from citemem import completion_response_schema, summary_response_schema


EXTRACTION_SYSTEM_PROMPT = (
    "Extract quote-backed memory updates from `new_sources` only (treat `overlap` as read-only context). "
    "Always call the `record_memory_updates` tool. Every evidence `quote` MUST be an exact substring of "
    "the cited source text. Use kind='fact', status='asserted' ONLY when `text` equals a new quote "
    "character-for-character. Never output status='verified'."
)

SUMMARY_SYSTEM_PROMPT = (
    "Summarize the provided current records accurately and call `record_memory_summary` citing every "
    "dependency in `based_on` with its exact (subject, key, revision)."
)


def _extract_tool_input(response: Any, tool_name: str) -> dict[str, Any]:
    for block in response.content:
        if getattr(block, "type", None) == "tool_use" and getattr(block, "name", None) == tool_name:
            return dict(block.input)
    raise ValueError(f"Anthropic response did not invoke required tool '{tool_name}'")


def make_anthropic_completion(
    client: Any,
    *,
    model: str = "claude-sonnet-4-5",
    max_tokens: int = 2048,
    system_prompt: str = EXTRACTION_SYSTEM_PROMPT,
):
    """Build a citemem completion callable backed by Anthropic Messages tool use."""
    tool_name = "record_memory_updates"
    schema = completion_response_schema()

    def completion(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            tools=[{
                "name": tool_name,
                "description": "Record quote-backed citemem extraction updates.",
                "input_schema": schema,
            }],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
        )
        return _extract_tool_input(resp, tool_name)

    return completion


def make_anthropic_summarizer(
    client: Any,
    *,
    model: str = "claude-sonnet-4-5",
    max_tokens: int = 1024,
    system_prompt: str = SUMMARY_SYSTEM_PROMPT,
):
    """Build a citemem summarizer callable backed by Anthropic Messages tool use."""
    tool_name = "record_memory_summary"
    schema = summary_response_schema()

    def summarizer(request: dict[str, Any]) -> dict[str, Any]:
        resp = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system_prompt,
            tools=[{
                "name": tool_name,
                "description": "Record a dependency-tracked citemem summary.",
                "input_schema": schema,
            }],
            tool_choice={"type": "tool", "name": tool_name},
            messages=[{"role": "user", "content": json.dumps(request, ensure_ascii=False)}],
        )
        return _extract_tool_input(resp, tool_name)

    return summarizer
