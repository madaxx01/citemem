"""Tests for derived artifacts (subject profiles/summaries) and dependency invalidation (Slice 3)."""
import sqlite3
import pytest

from citemem import Memory
from test_memory import change, response


def _fixture_summarizer(req):
    deps = [
        {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
        for r in req["records"]
    ]
    parts = [f"{r['subject']}/{r['key']}={r['status']}:{r['text']}" for r in req["records"]]
    return {
        "complete": True,
        "text": "SUMMARY: " + "; ".join(parts),
        "based_on": deps,
    }


def test_summarize_builds_scoped_subject_profile_and_renders_in_context(tmp_path):
    path = tmp_path / "art.db"
    seen = []

    def summarizer(req):
        assert not m._db.in_transaction
        seen.append(req)
        req["records"][0]["text"] = "TAMPERED"
        return _fixture_summarizer({
            **req,
            "records": [{**r, "text": "OldHTTP may be vulnerable"} for r in req["records"]],
        })

    with Memory(path, "A", completion=None, token_counter=len, summarizer=summarizer) as m:
        assert m.schema_version >= 3
        m.ingest("s1", "Server: OldHTTP", subject="host-1", origin="tool", observed_at=10)
        m.revise(change("s1", "Server: OldHTTP", subject="host-1"))
        m.completion = lambda req: response(req, [])
        m.process_pending()

        art = m.summarize(subject="host-1")
        assert art["kind"] == "subject_profile"
        assert art["artifact_key"] == "host-1"
        assert art["subject"] == "host-1"
        assert art["version"] == 1
        assert art["stale"] is False
        assert art["invalidated_reason"] is None
        assert art["observed_at"] == 10
        assert art["dependencies"] == [{"subject": "host-1", "key": "service", "revision": 1}]
        assert "SUMMARY:" in art["text"]
        assert len(seen) == 1

        # Fresh artifact appears in context and is counted in exact budget
        ctx = m.context("OldHTTP", budget=5000)
        assert len(ctx["derived_artifacts"]) == 1
        assert ctx["derived_artifacts"][0]["artifact_key"] == "host-1"
        assert ctx["degraded"] is False
        assert "SUMMARY:" in ctx["text"]
        assert ctx["count"] == len(ctx["text"]) <= 5000

        # Tight budget drops derived artifact before dropping authoritative record
        tight_budget = len(m.context("OldHTTP", budget=5000, include_artifacts=False)["text"])
        tight = m.context("OldHTTP", budget=tight_budget)
        assert tight["count"] == len(tight["text"]) <= tight_budget
        assert tight["omitted"] == 0
        assert tight["derived_artifacts"] == []
        assert tight["degraded"] is True

    # Namespace isolation
    with Memory(path, "B", completion=None, token_counter=len, summarizer=_fixture_summarizer) as b:
        assert b.artifacts(include_stale=True) == []
        assert b.context(budget=5000)["derived_artifacts"] == []


def test_dependency_invalidation_on_revision_verification_and_erasure(tmp_path):
    path = tmp_path / "inv.db"
    approve = lambda req: {"approved": True, "reason": "verified"}
    with Memory(path, "A", completion=None, token_counter=len,
                summarizer=_fixture_summarizer, verification_policy=approve) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host-1", origin="tool", observed_at=10)
        m.revise(change("s1", "Server: OldHTTP", subject="host-1", kind="fact",
                        status="asserted", text="Server: OldHTTP"))
        m.ingest("s2", "Server: Nginx", subject="host-2", origin="tool", observed_at=12)
        m.revise(change("s2", "Server: Nginx", subject="host-2", kind="fact",
                        status="asserted", text="Server: Nginx"))
        m.completion = lambda req: response(req, [])
        m.process_pending()

        p1 = m.summarize(subject="host-1")
        p2 = m.summarize(subject="host-2")
        ns_sum = m.summarize()  # namespace-wide summary
        assert ns_sum["kind"] == "summary" and ns_sum["subject"] is None
        assert len(m.artifacts()) == 3

        # Verifying host-1 invalidates host-1 profile and namespace summary, NOT host-2 profile!
        m.verify("host-1", "service", expected_revision=1,
                 evidence=[{"source_id": "s1", "quote": "Server: OldHTTP"}], verifier="auditor")
        fresh_keys = {(a["kind"], a["artifact_key"]) for a in m.artifacts()}
        assert fresh_keys == {("subject_profile", "host-2")}
        all_arts = {(a["kind"], a["artifact_key"]): a for a in m.artifacts(include_stale=True)}
        assert all_arts[("subject_profile", "host-1")]["stale"] is True
        assert all_arts[("summary", "namespace")]["stale"] is True
        assert all_arts[("subject_profile", "host-2")]["stale"] is False

        # Context NEVER renders stale artifacts and marks degraded=True
        ctx = m.context("OldHTTP", budget=5000)
        assert ctx["derived_artifacts"] == []
        assert "SUMMARY:" not in ctx["text"]
        assert ctx["degraded"] is True

        # Rebuilding host-1 profile bumps version and restores freshness
        p1_v2 = m.summarize(subject="host-1")
        assert p1_v2["version"] == p1["version"] + 1
        assert p1_v2["stale"] is False

        # Revising host-2 invalidates host-2 profile
        m.ingest("s3", "Patched Nginx", subject="host-2", origin="tool", observed_at=20)
        m.revise(change("s3", "Patched Nginx", subject="host-2", kind="fact",
                        status="refuted", text="Patched Nginx", expected_revision=1))
        all_arts = {(a["kind"], a["artifact_key"]): a for a in m.artifacts(include_stale=True)}
        assert all_arts[("subject_profile", "host-2")]["stale"] is True

        # Rebuild namespace summary, then erase host-1: host-1 profile deleted, namespace summary invalidated!
        m.summarize()
        erasure = m.erase_subject("host-1")
        assert erasure["deleted_artifacts"] == 1
        assert erasure["invalidated_artifacts"] == 1
        remaining = {(a["kind"], a["artifact_key"]): a for a in m.artifacts(include_stale=True)}
        assert ("subject_profile", "host-1") not in remaining
        assert remaining[("summary", "namespace")]["stale"] is True


def test_summarize_validation_snapshot_conflict_and_rollback(tmp_path):
    path = tmp_path / "art_guards.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.revise(change())

        # Missing summarizer fails closed
        with pytest.raises(ValueError, match="summarizer"):
            m.summarize(subject="host")

        # Fabricated dependency / malformed response fails closed
        for bad in (
            None,
            {"complete": False, "text": "x", "based_on": [{"subject": "host", "key": "service", "revision": 1}]},
            {"complete": True, "text": "", "based_on": [{"subject": "host", "key": "service", "revision": 1}]},
            {"complete": True, "text": "x", "based_on": []},
            {"complete": True, "text": "x", "based_on": [{"subject": "host", "key": "service", "revision": 99}]},
            {"complete": True, "text": "x", "based_on": [{"subject": "other", "key": "service", "revision": 1}]},
        ):
            m.summarizer = lambda req, b=bad: b
            with pytest.raises(ValueError):
                m.summarize(subject="host")
        assert m.artifacts(include_stale=True) == []

        # max_chars enforced before calling summarizer
        m.summarizer = lambda req: pytest.fail("should not call summarizer")
        with pytest.raises(ValueError, match="max_chars"):
            m.summarize(subject="host", max_chars=10)

    # Snapshot conflict when revision happens during summarizer call
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(
            path, "A", completion=None, token_counter=len) as b:
        a.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
        def racing_summarizer(req):
            b.revise(change("s2", "patched", status="refuted", expected_revision=1))
            return _fixture_summarizer(req)
        a.summarizer = racing_summarizer
        with pytest.raises(RuntimeError, match="snapshot"):
            a.summarize(subject="host")
        assert a.artifacts(include_stale=True) == []

    # Rollback on SQL trigger keeps artifact fresh when revision fails
    with Memory(path, "A", completion=None, token_counter=len, summarizer=_fixture_summarizer) as m:
        m.summarize(subject="host")
        m.ingest("s3", "reopened probe", subject="host", origin="tool", observed_at=30)
        m._db.execute("""CREATE TRIGGER fail_scope BEFORE UPDATE ON scopes
                         BEGIN SELECT RAISE(ABORT, 'injected rollback'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="injected rollback"):
            m.revise(change("s3", "reopened probe", expected_revision=2))
        assert m.artifacts()[0]["stale"] is False
        assert not m._db.in_transaction
