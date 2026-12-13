"""Tests for with_repair, with_async_repair, refresh_stale_artifacts, and Ollama adapter."""
from __future__ import annotations

import asyncio
import importlib.util
import io
import json
from pathlib import Path
import pytest

from citemem import (
    AsyncMemory,
    Memory,
    ValidationError,
    refresh_stale_artifacts,
    refresh_stale_artifacts_async,
    with_async_repair,
    with_repair,
)

ROOT = Path(__file__).resolve().parents[1]


def test_with_repair_succeeds_without_retry_when_valid():
    repair_calls = 0

    def base(req):
        s = req["new_sources"][0]
        return {
            "complete": True,
            "processed_ids": [s["source_id"]],
            "changes": [{
                "key": "city",
                "subject": s["subject"],
                "text": "Moved to Portland",
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": s["source_id"], "quote": "Moved to Portland"}],
            }],
        }

    def repair(req, bad, err):
        nonlocal repair_calls
        repair_calls += 1
        return bad

    wrapped = with_repair(base, repair, max_retries=1)
    with Memory(":memory:", "A", completion=wrapped, token_counter=len) as m:
        m.ingest("s1", "Moved to Portland last week", subject="user:alex", origin="user", observed_at=100)
        assert m.process_pending() == 1
        assert repair_calls == 0
        assert m.retrieve("Portland")[0]["text"] == "Moved to Portland"


def test_with_repair_self_repairs_validation_error_on_single_retry():
    retry_events: list[tuple[int, str]] = []

    def buggy_first_pass(req):
        s = req["new_sources"][0]
        # Paraphrases instead of verbatim quote -> fails validate_response!
        return {
            "complete": True,
            "processed_ids": [s["source_id"]],
            "changes": [{
                "key": "city",
                "subject": s["subject"],
                "text": "Lives in Portland now",
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": s["source_id"], "quote": "Moved to Portland"}],
            }],
        }

    def repair(req, bad_answer, err_msg):
        assert "direct new evidence quotes" in err_msg
        fixed = json.loads(json.dumps(bad_answer))
        fixed["changes"][0]["text"] = fixed["changes"][0]["evidence"][0]["quote"]
        return fixed

    wrapped = with_repair(
        buggy_first_pass,
        repair,
        max_retries=1,
        on_retry=lambda attempt, err: retry_events.append((attempt, err)),
    )
    with Memory(":memory:", "A", completion=wrapped, token_counter=len) as m:
        m.ingest("s1", "Moved to Portland last week", subject="user:alex", origin="user", observed_at=100)
        assert m.process_pending() == 1
        assert len(retry_events) == 1
        assert retry_events[0][0] == 1
        rec = m.retrieve("Portland")[0]
        assert rec["text"] == "Moved to Portland"
        assert rec["status"] == "asserted"


def test_with_repair_fails_closed_after_exhausting_retries():
    def always_bad(req):
        return {"complete": True, "processed_ids": [], "changes": []}

    def still_bad(req, bad, err):
        return bad

    wrapped = with_repair(always_bad, still_bad, max_retries=1)
    with Memory(":memory:", "A", completion=wrapped, token_counter=len) as m:
        m.ingest("s1", "Hello world", subject="user:alex", origin="user", observed_at=100)
        with pytest.raises(ValidationError):
            m.process_pending()
        # Checkpoint must NOT advance on failed repair
        assert m.checkpoint == 0


def test_with_repair_validates_arguments():
    noop = lambda *a, **k: {}
    with pytest.raises(ValidationError):
        with_repair("not-callable", noop)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        with_repair(noop, "not-callable")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        with_repair(noop, noop, max_retries=-1)
    with pytest.raises(ValidationError):
        with_repair(noop, noop, max_retries=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        with_repair(noop, noop, on_retry="bad")  # type: ignore[arg-type]


def test_with_async_repair_and_refresh_stale_artifacts_async(tmp_path):
    async def run():
        async def bad_first(req):
            s = req["new_sources"][0]
            return {
                "complete": True,
                "processed_ids": [s["source_id"]],
                "changes": [{
                    "key": "pet",
                    "subject": s["subject"],
                    "text": "Has a dog named Maple",  # non-verbatim!
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": s["source_id"], "quote": "adopted Maple"}],
                }],
            }

        async def fix_second(req, bad, err):
            fixed = json.loads(json.dumps(bad))
            fixed["changes"][0]["text"] = "adopted Maple"
            return fixed

        async def summarizer(req):
            texts = [r["text"] for r in req["records"]]
            return {
                "complete": True,
                "text": "Summary: " + "; ".join(texts),
                "based_on": [
                    {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                    for r in req["records"]
                ],
            }

        wrapped = with_async_repair(bad_first, fix_second, max_retries=1)
        async with AsyncMemory(
            tmp_path / "async_repair.db",
            "A",
            completion=wrapped,
            summarizer=summarizer,
            token_counter=len,
        ) as mem:
            await mem.ingest("s1", "We adopted Maple today!", subject="user:alex", origin="user", observed_at=100)
            assert await mem.process_pending() == 1
            art1 = await mem.summarize(kind="subject_profile", subject="user:alex")
            assert art1["stale"] is False and art1["version"] == 1

            # Mutate record -> profile flips stale=True
            await mem.ingest("s2", "Maple is a golden retriever", subject="user:alex", origin="user", observed_at=200)
            await mem.revise({
                "key": "pet",
                "subject": "user:alex",
                "text": "Maple is a golden retriever",
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 1,
                "evidence": [{"source_id": "s2", "quote": "Maple is a golden retriever"}],
            })
            ctx_before = await mem.context("Maple", budget=2000)
            assert ctx_before["stale_artifacts"] == 1
            assert ctx_before["degraded"] is True

            # One-call async refresh rebuilds stale profile cleanly
            refreshed = await refresh_stale_artifacts_async(mem, subject="user:alex")
            assert len(refreshed) == 1
            assert refreshed[0]["version"] == 2
            assert refreshed[0]["stale"] is False
            assert "golden retriever" in refreshed[0]["text"]

            ctx_after = await mem.context("Maple", budget=2000)
            assert ctx_after["stale_artifacts"] == 0

    asyncio.run(run())


def test_refresh_stale_artifacts_sync_respects_subject_filter():
    def summarizer(req):
        return {
            "complete": True,
            "text": " | ".join(r["text"] for r in req["records"]),
            "based_on": [
                {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                for r in req["records"]
            ],
        }

    with Memory(":memory:", "A", summarizer=summarizer, token_counter=len) as m:
        for subj, sid, txt in [("u:1", "s1", "Lives in Seattle"), ("u:2", "s2", "Lives in Austin")]:
            m.ingest(sid, txt, subject=subj, origin="user", observed_at=100)
            m.revise({
                "key": "city",
                "subject": subj,
                "text": txt,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": sid, "quote": txt}],
            })
            m.summarize(kind="subject_profile", subject=subj)

        # Invalidate both profiles
        m.ingest("s3", "Moved to Portland", subject="u:1", origin="user", observed_at=200)
        m.revise({
            "key": "city",
            "subject": "u:1",
            "text": "Moved to Portland",
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 1,
            "evidence": [{"source_id": "s3", "quote": "Moved to Portland"}],
        })
        m.ingest("s4", "Moved to Denver", subject="u:2", origin="user", observed_at=200)
        m.revise({
            "key": "city",
            "subject": "u:2",
            "text": "Moved to Denver",
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 1,
            "evidence": [{"source_id": "s4", "quote": "Moved to Denver"}],
        })

        # Refresh only u:1 first
        r1 = refresh_stale_artifacts(m, subject="u:1")
        assert len(r1) == 1 and r1[0]["subject"] == "u:1" and r1[0]["stale"] is False
        # u:2 is still stale until refreshed
        r2 = refresh_stale_artifacts(m)
        assert len(r2) == 1 and r2[0]["subject"] == "u:2" and r2[0]["stale"] is False
        # Third call is a no-op
        assert refresh_stale_artifacts(m) == []


def test_ollama_adapter_extract_repair_and_summarize(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "ollama_adapter",
        ROOT / "examples" / "adapters" / "ollama_adapter.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    calls: list[dict] = []

    class _FakeResp:
        def __init__(self, payload: dict):
            self._data = json.dumps({"message": {"content": json.dumps(payload)}}).encode("utf-8")

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(req, timeout=120.0):
        body = json.loads(req.data.decode("utf-8"))
        calls.append(body)
        if len(calls) == 1:
            # First call returns paraphrased fact -> triggers with_repair!
            return _FakeResp({
                "complete": True,
                "processed_ids": ["s1"],
                "changes": [{
                    "key": "city",
                    "subject": "u:1",
                    "text": "Relocated to Portland",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "s1", "quote": "Moved to Portland"}],
                }],
            })
        if len(calls) == 2:
            # Repair call fixes verbatim quote
            return _FakeResp({
                "complete": True,
                "processed_ids": ["s1"],
                "changes": [{
                    "key": "city",
                    "subject": "u:1",
                    "text": "Moved to Portland",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "s1", "quote": "Moved to Portland"}],
                }],
            })
        return _FakeResp({
            "complete": True,
            "text": "User moved to Portland.",
            "based_on": [{"subject": "u:1", "key": "city", "revision": 1}],
        })

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)

    with Memory(
        ":memory:",
        "A",
        completion=mod.make_ollama_completion(model="qwen4-35b-a3b-abliterated", max_retries=1),
        summarizer=mod.make_ollama_summarizer(model="qwen4-35b-a3b-abliterated"),
        token_counter=len,
    ) as m:
        m.ingest("s1", "Moved to Portland last month", subject="u:1", origin="user", observed_at=100)
        assert m.process_pending() == 1
        assert len(calls) == 2  # base + 1 repair
        art = m.summarize(kind="subject_profile", subject="u:1")
        assert art["text"] == "User moved to Portland."
        assert len(calls) == 3
