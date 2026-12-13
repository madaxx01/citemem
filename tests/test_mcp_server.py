"""End-to-end tests for the zero-dependency citemem-mcp JSON-RPC 2.0 stdio server."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from citemem import CiteMemMCPServer, __version__

ROOT = Path(__file__).resolve().parents[1]


def _rpc(method: str, params: dict | None = None, req_id: int | None = 1) -> dict:
    msg: dict = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        msg["id"] = req_id
    if params is not None:
        msg["params"] = params
    return msg


def _tool_payload(resp: dict) -> tuple[bool, dict]:
    result = resp["result"]
    return bool(result["isError"]), json.loads(result["content"][0]["text"])


def test_mcp_initialize_list_and_full_provenance_lifecycle(tmp_path):
    db_path = tmp_path / "mcp.db"
    with CiteMemMCPServer(db_path, "work") as srv:
        # 1. Initialize handshake & notification
        init = srv.handle_message(_rpc("initialize", {"protocolVersion": "2025-03-26"}, 1))
        assert init is not None
        assert init["result"]["protocolVersion"] == "2025-03-26"
        assert init["result"]["serverInfo"] == {"name": "citemem-mcp", "version": __version__}
        assert srv.handle_message(_rpc("notifications/initialized", req_id=None)) is None
        assert srv.handle_message(_rpc("ping", req_id=2))["result"] == {}

        # 2. Tool discovery
        listed = srv.handle_message(_rpc("tools/list", req_id=3))
        tool_names = {t["name"] for t in listed["result"]["tools"]}
        assert {
            "citemem_ingest",
            "citemem_remember",
            "citemem_revise",
            "citemem_verify",
            "citemem_retrieve",
            "citemem_history",
            "citemem_context",
            "citemem_artifacts",
            "citemem_status",
            "citemem_erase_subject",
        }.issubset(tool_names)

        # 3. Remember a quote-backed fact (rev 1)
        err, data = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_remember",
                        "arguments": {
                            "subject": "user:alex",
                            "key": "city",
                            "source_text": "We live in Seattle near Green Lake.",
                            "quote": "We live in Seattle",
                            "origin": "user",
                        },
                    },
                    4,
                )
            )
        )
        assert err is False
        assert data["record"]["revision"] == 1
        assert data["record"]["status"] == "asserted"
        src1_id = data["source_id"]

        # 4. Verify fact through policy
        err, ver = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_verify",
                        "arguments": {
                            "subject": "user:alex",
                            "key": "city",
                            "expected_revision": 1,
                            "evidence": [{"source_id": src1_id, "quote": "We live in Seattle"}],
                            "verifier": "alex",
                            "reason": "Confirmed directly",
                        },
                    },
                    5,
                )
            )
        )
        assert err is False
        assert ver["record"]["status"] == "verified"
        assert ver["record"]["revision"] == 2

        # 5. Attempting a fabricated quote returns isError=True with exact ValidationError
        err, bad = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_remember",
                        "arguments": {
                            "subject": "user:alex",
                            "key": "pet",
                            "source_text": "Thinking about getting a dog someday.",
                            "quote": "Adopted a golden retriever",
                        },
                    },
                    6,
                )
            )
        )
        assert err is True
        assert bad["error"] == "ValidationError"
        assert "substring" in bad["message"]

        # 6. Refute verified fact with newer observation via ingest + revise
        err, ing2 = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_ingest",
                        "arguments": {
                            "source_id": "move-2",
                            "text": "Update: we moved to Portland last week.",
                            "subject": "user:alex",
                            "origin": "user",
                            "observed_at": ver["record"]["observed_at"] + 10,
                        },
                    },
                    7,
                )
            )
        )
        assert err is False and ing2["inserted"] is True

        err, ref = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_revise",
                        "arguments": {
                            "subject": "user:alex",
                            "key": "city",
                            "text": "Moved away from Seattle to Portland",
                            "kind": "fact",
                            "status": "refuted",
                            "expected_revision": 2,
                            "evidence": [{"source_id": "move-2", "quote": "we moved to Portland last week"}],
                        },
                    },
                    8,
                )
            )
        )
        assert err is False
        assert ref["record"]["revision"] == 3
        assert ref["record"]["status"] == "refuted"

        # 7. Searching old term "Seattle" resolves to rev 3 (refuted) & history has 3 revisions
        err, ret = _tool_payload(
            srv.handle_message(
                _rpc("tools/call", {"name": "citemem_retrieve", "arguments": {"query": "Seattle"}}, 9)
            )
        )
        assert err is False
        assert ret["count"] == 1
        assert ret["records"][0]["revision"] == 3

        err, hist = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {"name": "citemem_history", "arguments": {"subject": "user:alex", "key": "city"}},
                    10,
                )
            )
        )
        assert err is False
        assert [r["status"] for r in hist["revisions"]] == ["asserted", "verified", "refuted"]

        # 8. Context & status
        err, ctx = _tool_payload(
            srv.handle_message(
                _rpc("tools/call", {"name": "citemem_context", "arguments": {"query": "Portland", "budget": 2000}}, 11)
            )
        )
        assert err is False
        assert "Portland" in ctx["text"]
        assert ctx["count"] <= 2000

        err, status = _tool_payload(
            srv.handle_message(_rpc("tools/call", {"name": "citemem_status", "arguments": {}}, 12))
        )
        assert err is False
        assert status["namespace"] == "work"
        assert status["fts5_enabled"] is True

        # 9. Erase requires confirm=true
        err, denied = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {"name": "citemem_erase_subject", "arguments": {"subject": "user:alex", "confirm": False}},
                    13,
                )
            )
        )
        assert err is True

        err, erased = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {"name": "citemem_erase_subject", "arguments": {"subject": "user:alex", "confirm": True}},
                    14,
                )
            )
        )
        assert err is False
        assert erased["deleted_revisions"] == 3


def test_mcp_read_only_mode_blocks_writes(tmp_path):
    with CiteMemMCPServer(tmp_path / "ro.db", "default", read_only=True) as srv:
        listed = srv.handle_message(_rpc("tools/list", req_id=1))
        names = {t["name"] for t in listed["result"]["tools"]}
        assert "citemem_retrieve" in names
        assert "citemem_remember" not in names
        assert "citemem_erase_subject" not in names

        err, payload = _tool_payload(
            srv.handle_message(
                _rpc(
                    "tools/call",
                    {
                        "name": "citemem_remember",
                        "arguments": {
                            "subject": "u:1",
                            "key": "k",
                            "source_text": "hello",
                            "quote": "hello",
                        },
                    },
                    2,
                )
            )
        )
        assert err is True
        assert "read-only" in payload["message"]


def test_mcp_stdio_subprocess_roundtrip(tmp_path):
    db_path = tmp_path / "stdio.db"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    requests = [
        _rpc("initialize", {"protocolVersion": "2024-11-05"}, 1),
        _rpc("notifications/initialized", req_id=None),
        _rpc(
            "tools/call",
            {
                "name": "citemem_remember",
                "arguments": {
                    "subject": "project:core",
                    "key": "db",
                    "source_text": "We store local agent memory in SQLite.",
                    "quote": "local agent memory in SQLite",
                },
            },
            2,
        ),
        _rpc("tools/call", {"name": "citemem_retrieve", "arguments": {"query": "SQLite"}}, 3),
    ]
    stdin_payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "citemem.mcp_server", "--db", str(db_path), "--namespace", "cli-test"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    # Notification produces no output -> 3 responses for IDs 1, 2, 3
    assert [l["id"] for l in lines] == [1, 2, 3]
    err, ret = _tool_payload(lines[2])
    assert err is False
    assert ret["count"] == 1
    assert ret["records"][0]["text"] == "local agent memory in SQLite"
