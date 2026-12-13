"""Zero-dependency Model Context Protocol (MCP) stdio server for citemem.

Implements JSON-RPC 2.0 over newline-delimited stdin/stdout using Python stdlib only
(no external MCP SDK required), exposing citemem's quote-backed SQLite memory to
Claude Desktop, Cursor, Codex, Antigravity, and any other MCP-compatible client.

CLI usage:
    citemem-mcp --db ~/.citemem/memory.db --namespace default
    uvx --from citemem citemem-mcp --db ~/.citemem/memory.db --namespace work
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time
import uuid
from typing import Any, Callable, TextIO

from .exceptions import CiteMemError, ValidationError
from .memory import Memory

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2024-11-05"

_READ_ONLY_TOOLS = frozenset({
    "citemem_retrieve",
    "citemem_history",
    "citemem_context",
    "citemem_artifacts",
    "citemem_status",
})


def _tool_definitions(*, read_only: bool = False) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "citemem_ingest",
            "description": (
                "Append an immutable source observation to the citemem SQLite journal. "
                "Every stored memory must later cite an exact verbatim substring from an ingested source."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "source_id": {
                        "type": "string",
                        "description": "Unique immutable ID for this source (auto-generated if omitted).",
                    },
                    "text": {
                        "type": "string",
                        "description": "Exact raw source text (e.g. user message or tool output).",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Entity or topic scope (e.g. 'user:alex', 'project:api').",
                    },
                    "origin": {
                        "type": "string",
                        "enum": ["user", "tool", "agent", "persona"],
                        "description": "Source origin. Only 'user' and 'tool' may back facts or refutations.",
                    },
                    "observed_at": {
                        "type": "number",
                        "description": "UTC Unix timestamp in seconds (defaults to current time).",
                    },
                },
                "required": ["text", "subject", "origin"],
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_remember",
            "description": (
                "Ingest a source observation and record an evidence-backed memory in one atomic step. "
                "Enforces citemem's strict invariants: `quote` must be an exact verbatim substring of "
                "`source_text`; asserted facts require origin in {'user','tool'} and `text == quote` "
                "(defaults `text` to `quote` for facts)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Entity/topic scope (e.g. 'user:alex')."},
                    "key": {"type": "string", "description": "Memory key within subject (e.g. 'city', 'editor')."},
                    "source_text": {"type": "string", "description": "Full raw source observation text."},
                    "quote": {
                        "type": "string",
                        "description": "Exact verbatim substring of source_text proving this memory.",
                    },
                    "text": {
                        "type": "string",
                        "description": "Memory text. For kind='fact' + status='asserted', must equal quote (auto-filled from quote if omitted).",
                    },
                    "kind": {
                        "type": "string",
                        "enum": ["fact", "hypothesis"],
                        "default": "fact",
                    },
                    "status": {
                        "type": "string",
                        "enum": ["asserted", "tentative", "refuted"],
                        "default": "asserted",
                    },
                    "origin": {
                        "type": "string",
                        "enum": ["user", "tool", "agent", "persona"],
                        "default": "user",
                    },
                    "source_id": {
                        "type": "string",
                        "description": "Optional source ID (auto-generated if omitted).",
                    },
                    "expected_revision": {
                        "type": "integer",
                        "minimum": 0,
                        "description": "Expected current revision (0 for new key; if omitted, uses current latest revision).",
                    },
                    "observed_at": {
                        "type": "number",
                        "description": "UTC Unix seconds (defaults to current time, strictly advancing past prior revision).",
                    },
                },
                "required": ["subject", "key", "source_text", "quote"],
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_revise",
            "description": (
                "Create a new append-only revision (or refutation) for `(subject, key)` citing one or more "
                "already-ingested sources with exact verbatim quotes. Atomically marks dependent derived artifacts stale."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "key": {"type": "string"},
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": ["fact", "hypothesis"]},
                    "status": {"type": "string", "enum": ["asserted", "tentative", "refuted"]},
                    "expected_revision": {"type": "integer", "minimum": 0},
                    "evidence": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "source_id": {"type": "string"},
                                "quote": {"type": "string"},
                            },
                            "required": ["source_id", "quote"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["subject", "key", "text", "kind", "status", "expected_revision", "evidence"],
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_verify",
            "description": (
                "Promote an asserted fact to `verified` with audit metadata (verifier, reason, timestamp). "
                "Verified facts cannot be downgraded to asserted."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "key": {"type": "string"},
                    "expected_revision": {"type": "integer", "minimum": 1},
                    "evidence": {
                        "type": "array",
                        "minItems": 1,
                        "items": {
                            "type": "object",
                            "properties": {
                                "source_id": {"type": "string"},
                                "quote": {"type": "string"},
                            },
                            "required": ["source_id", "quote"],
                            "additionalProperties": False,
                        },
                    },
                    "verifier": {"type": "string", "description": "Identity of the person or policy approving verification."},
                    "reason": {"type": "string", "description": "Why this fact is verified."},
                },
                "required": ["subject", "key", "expected_revision", "evidence", "verifier", "reason"],
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_retrieve",
            "description": (
                "Search quote-backed current memories in the active namespace. "
                "Matches current and historical revision text (so searching an outdated term resolves to the "
                "current updated conclusion) while returning only current revisions."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "default": "",
                        "description": "Whitespace-AND substring search query (empty returns all current records).",
                    },
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_history",
            "description": (
                "Return the full append-only revision history for `(subject, key)`, including superseded "
                "revisions, verbatim quotes, source IDs, and verification audit metadata."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "key": {"type": "string"},
                },
                "required": ["subject", "key"],
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_context",
            "description": (
                "Render a strictly budgeted prompt context block for a query, returning exact character "
                "count, `omitted`, `stale_artifacts`, `pending`, and explicit `degraded` flags."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "default": ""},
                    "budget": {"type": "integer", "minimum": 1, "default": 4000},
                    "include_artifacts": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_artifacts",
            "description": "List derived summary/profile artifacts and inspect their `stale` invalidation state.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Optional subject filter."},
                    "include_stale": {"type": "boolean", "default": True},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_status",
            "description": "Return namespace diagnostics: schema version, FTS5 trigram status, record counts, and checkpoint.",
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
        {
            "name": "citemem_erase_subject",
            "description": (
                "Permanently erase all sources, revisions, verifications, artifacts, and embeddings for a subject "
                "(GDPR right-to-erasure). Requires confirm=true."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string"},
                    "confirm": {"type": "boolean", "description": "Must be true to execute erasure."},
                },
                "required": ["subject", "confirm"],
                "additionalProperties": False,
            },
        },
    ]
    if read_only:
        return [t for t in tools if t["name"] in _READ_ONLY_TOOLS]
    return tools


def _default_verification_policy(req: dict[str, Any]) -> dict[str, Any]:
    verifier = str(req.get("verifier") or "").strip()
    reason = str(req.get("reason") or "").strip()
    if not verifier or not reason:
        return {"approved": False, "reason": "verifier and reason must both be nonempty"}
    return {"approved": True, "reason": f"approved by {verifier}"}


class CiteMemMCPServer:
    """In-process JSON-RPC 2.0 MCP server backed by a scoped `citemem.Memory`."""

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        namespace: str = "default",
        *,
        wal: bool = True,
        busy_timeout_ms: int = 5000,
        read_only: bool = False,
        server_version: str | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.namespace = namespace
        self.read_only = read_only
        if server_version is None:
            from . import __version__
            server_version = __version__
        self.server_version = server_version

        if self.db_path != ":memory:":
            Path(self.db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
            resolved = str(Path(self.db_path).expanduser().resolve())
        else:
            resolved = ":memory:"

        self.memory = Memory(
            resolved,
            namespace,
            token_counter=len,
            counter_name="chars",
            verification_policy=_default_verification_policy,
            wal=wal,
            busy_timeout_ms=busy_timeout_ms,
        )
        self._tools = _tool_definitions(read_only=read_only)
        self._allowed_tool_names = {t["name"] for t in self._tools}

    def close(self) -> None:
        self.memory.close()

    def __enter__(self) -> CiteMemMCPServer:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self._allowed_tool_names:
            raise ValidationError(
                f"tool '{name}' is not available"
                + (" in read-only mode" if self.read_only else "")
            )
        if not isinstance(arguments, dict):
            raise ValidationError("tool arguments must be a JSON object")

        mem = self.memory
        if name == "citemem_ingest":
            sid = arguments.get("source_id") or f"mcp-{uuid.uuid4().hex[:12]}"
            obs = arguments.get("observed_at")
            if obs is None:
                obs = round(time.time(), 3)
            inserted = mem.ingest(
                sid,
                arguments["text"],
                subject=arguments["subject"],
                origin=arguments["origin"],
                observed_at=obs,
            )
            return {"source_id": sid, "inserted": inserted, "observed_at": obs}

        if name == "citemem_remember":
            subject = arguments["subject"]
            key = arguments["key"]
            source_text = arguments["source_text"]
            quote = arguments["quote"]
            kind = arguments.get("kind", "fact")
            status = arguments.get("status", "asserted")
            origin = arguments.get("origin", "user")
            text = arguments.get("text")
            if text is None:
                text = quote

            existing = mem.history(subject, key)
            expected_rev = arguments.get("expected_revision")
            if expected_rev is None:
                expected_rev = existing[-1]["revision"] if existing else 0

            obs = arguments.get("observed_at")
            if obs is None:
                now = round(time.time(), 3)
                if existing:
                    min_next = max(r["observed_at"] for r in existing) + 0.001
                    obs = max(now, round(min_next, 3))
                else:
                    obs = now

            sid = arguments.get("source_id") or f"mcp-{uuid.uuid4().hex[:12]}"
            mem.ingest(sid, source_text, subject=subject, origin=origin, observed_at=obs)
            rec = mem.revise({
                "subject": subject,
                "key": key,
                "text": text,
                "kind": kind,
                "status": status,
                "expected_revision": expected_rev,
                "evidence": [{"source_id": sid, "quote": quote}],
            })
            return {"source_id": sid, "record": rec}

        if name == "citemem_revise":
            rec = mem.revise({
                "subject": arguments["subject"],
                "key": arguments["key"],
                "text": arguments["text"],
                "kind": arguments["kind"],
                "status": arguments["status"],
                "expected_revision": arguments["expected_revision"],
                "evidence": arguments["evidence"],
            })
            return {"record": rec}

        if name == "citemem_verify":
            rec = mem.verify(
                arguments["subject"],
                arguments["key"],
                expected_revision=arguments["expected_revision"],
                evidence=arguments["evidence"],
                verifier=arguments["verifier"],
                reason=arguments["reason"],
            )
            return {"record": rec}

        if name == "citemem_retrieve":
            query = arguments.get("query", "")
            records = mem.retrieve(query, mode="lexical")
            return {"query": query, "count": len(records), "records": records}

        if name == "citemem_history":
            records = mem.history(arguments["subject"], arguments["key"])
            return {
                "subject": arguments["subject"],
                "key": arguments["key"],
                "count": len(records),
                "revisions": records,
            }

        if name == "citemem_context":
            ctx = mem.context(
                arguments.get("query", ""),
                budget=arguments.get("budget", 4000),
                include_artifacts=arguments.get("include_artifacts", True),
                mode="lexical",
            )
            return dict(ctx)

        if name == "citemem_artifacts":
            arts = mem.artifacts(
                subject=arguments.get("subject"),
                include_stale=arguments.get("include_stale", True),
            )
            return {"count": len(arts), "artifacts": arts}

        if name == "citemem_status":
            return {
                "namespace": mem.namespace,
                "schema_version": mem.schema_version,
                "fts5_enabled": mem.fts5_enabled,
                "checkpoint": mem.checkpoint,
                "current_records": len(mem.retrieve()),
                "total_sources": len(mem.sources()),
                "read_only": self.read_only,
            }

        if name == "citemem_erase_subject":
            if arguments.get("confirm") is not True:
                raise ValidationError("citemem_erase_subject requires confirm=true")
            report = mem.erase_subject(arguments["subject"])
            return dict(report)

        raise ValidationError(f"unknown tool: {name}")

    def handle_message(self, msg: Any) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification. Returns None for notifications."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
            }

        has_id = "id" in msg
        req_id = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        # Notifications have no `id` and must not emit a response.
        if not has_id:
            return None

        if method == "initialize":
            requested = params.get("protocolVersion") if isinstance(params, dict) else None
            version = (
                requested
                if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
                else DEFAULT_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "citemem-mcp", "version": self.server_version},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self._tools}}

        if method == "tools/call":
            if not isinstance(params, dict) or not isinstance(params.get("name"), str):
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": "tools/call requires string 'name'"},
                }
            tool_name = params["name"]
            arguments = params.get("arguments")
            if arguments is None:
                arguments = {}
            try:
                result = self._call_tool(tool_name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
                        ],
                        "isError": False,
                    },
                }
            except (CiteMemError, KeyError, TypeError, ValueError) as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(
                                    {"error": type(exc).__name__, "message": str(exc)},
                                    ensure_ascii=False,
                                ),
                            }
                        ],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(
        self,
        stdin: TextIO | None = None,
        stdout: TextIO | None = None,
    ) -> None:
        in_stream = stdin if stdin is not None else sys.stdin
        out_stream = stdout if stdout is not None else sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()


def main(argv: list[str] | None = None) -> None:
    default_db = os.environ.get("CITEMEM_DB") or str(Path.home() / ".citemem" / "memory.db")
    default_ns = os.environ.get("CITEMEM_NAMESPACE") or "default"

    parser = argparse.ArgumentParser(
        prog="citemem-mcp",
        description="Zero-dependency MCP stdio server for citemem quote-backed SQLite memory.",
    )
    parser.add_argument(
        "--db",
        default=default_db,
        help="Path to SQLite database (default: $CITEMEM_DB or ~/.citemem/memory.db).",
    )
    parser.add_argument(
        "--namespace",
        default=default_ns,
        help="Scoped namespace inside the SQLite database (default: $CITEMEM_NAMESPACE or 'default').",
    )
    parser.add_argument(
        "--no-wal",
        action="store_true",
        help="Disable SQLite WAL journal mode.",
    )
    parser.add_argument(
        "--busy-timeout-ms",
        type=int,
        default=5000,
        help="SQLite busy timeout in milliseconds (default: 5000).",
    )
    parser.add_argument(
        "--read-only",
        action="store_true",
        help="Expose only read-only retrieval/history/context/status tools.",
    )
    args = parser.parse_args(argv)

    with CiteMemMCPServer(
        args.db,
        args.namespace,
        wal=not args.no_wal,
        busy_timeout_ms=args.busy_timeout_ms,
        read_only=args.read_only,
    ) as server:
        server.serve_stdio()


if __name__ == "__main__":
    main()
