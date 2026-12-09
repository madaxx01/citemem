"""JSON Schema definitions for citemem's strict extraction and summary contracts.

Pass these schemas directly to provider structured-output APIs (OpenAI,
Anthropic, Google Gemini, or local structured-decoding servers). Both helpers
return fresh dictionaries so callers may safely customize metadata fields.
"""
from __future__ import annotations

from typing import Any


def completion_response_schema() -> dict[str, Any]:
    """Return a strict JSON Schema matching citemem's completion response dict."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["complete", "processed_ids", "changes"],
        "properties": {
            "complete": {
                "type": "boolean",
                "const": True,
                "description": "Must be true when all new_sources were processed.",
            },
            "processed_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Every source_id from new_sources, in exact order.",
            },
            "changes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "key",
                        "subject",
                        "text",
                        "kind",
                        "status",
                        "expected_revision",
                        "evidence",
                    ],
                    "properties": {
                        "key": {"type": "string", "minLength": 1},
                        "subject": {"type": "string", "minLength": 1},
                        "text": {"type": "string", "minLength": 1},
                        "kind": {"type": "string", "enum": ["hypothesis", "fact"]},
                        "status": {
                            "type": "string",
                            "enum": ["tentative", "asserted", "refuted"],
                            "description": (
                                "hypothesis: tentative|refuted; fact: asserted|refuted. "
                                "'verified' is reserved for host verification policies."
                            ),
                        },
                        "expected_revision": {"type": "integer", "minimum": 0},
                        "evidence": {
                            "type": "array",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "additionalProperties": False,
                                "required": ["source_id", "quote"],
                                "properties": {
                                    "source_id": {"type": "string", "minLength": 1},
                                    "quote": {
                                        "type": "string",
                                        "minLength": 1,
                                        "description": "Exact verbatim substring of the cited source's text.",
                                    },
                                },
                            },
                        },
                    },
                },
            },
        },
    }


def summary_response_schema() -> dict[str, Any]:
    """Return a strict JSON Schema matching citemem's summarizer response dict."""
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["complete", "text", "based_on"],
        "properties": {
            "complete": {"type": "boolean", "const": True},
            "text": {"type": "string", "minLength": 1},
            "based_on": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["subject", "key", "revision"],
                    "properties": {
                        "subject": {"type": "string", "minLength": 1},
                        "key": {"type": "string", "minLength": 1},
                        "revision": {"type": "integer", "minimum": 1},
                    },
                },
            },
        },
    }
