"""Tests for explicit host-gated verification policy (Slice 2)."""
import sqlite3
import pytest

from citemem import Memory
from test_memory import change, response


def _approve_all(request):
    return {"approved": True, "reason": f"approved by test policy for {request['verifier']}"}


def _seed_asserted_fact(m, *, source_id="s1", text="Server: OldHTTP/1.0", subject="host", observed_at=10):
    m.ingest(source_id, text, subject=subject, origin="tool", observed_at=observed_at)
    m.revise(change(source_id, text, subject=subject, kind="fact", status="asserted", text=text))


def test_verify_promotes_asserted_fact_with_policy_and_audit_provenance(tmp_path):
    path = tmp_path / "ver.db"
    seen = []

    def policy(req):
        assert not m._db.in_transaction
        seen.append(req)
        # Mutating the detached request must not affect stored provenance
        req["current"]["text"] = "TAMPERED"
        req["evidence"][0]["quote"] = "TAMPERED"
        return {"approved": True, "reason": "independent probe corroborated"}

    with Memory(path, "A", completion=None, token_counter=len, verification_policy=policy) as m:
        assert m.schema_version >= 2
        _seed_asserted_fact(m, source_id="s1", text="Server: OldHTTP/1.0", observed_at=10)
        m.ingest("s2", "Independent scan confirms Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=20)

        verified = m.verify(
            "host", "service",
            expected_revision=1,
            evidence=[{"source_id": "s2", "quote": "Server: OldHTTP/1.0"}],
            verifier="qa-auditor",
            reason="second independent scan",
        )
        assert verified["revision"] == 2
        assert verified["kind"] == "fact"
        assert verified["status"] == "verified"
        assert verified["text"] == "Server: OldHTTP/1.0"
        assert verified["observed_at"] == 20
        assert verified["verification"] == {
            "verifier": "qa-auditor",
            "reason": "second independent scan",
            "policy_reason": "independent probe corroborated",
            "verified_at": 20.0,
        }
        assert len(seen) == 1
        assert m.checkpoint == 0  # verify does not consume journal sources

        current = m.retrieve("OldHTTP")[0]
        assert current["status"] == "verified"
        assert current["verification"]["verifier"] == "qa-auditor"

        hist = m.history("host", "service")
        assert [h["status"] for h in hist] == ["asserted", "verified"]
        assert "verification" not in hist[0]
        assert hist[1]["verification"]["policy_reason"] == "independent probe corroborated"

        # Scoped to namespace A
        with Memory(path, "B", completion=None, token_counter=len, verification_policy=_approve_all) as b:
            assert b.retrieve("OldHTTP") == []
            assert b.history("host", "service") == []


def test_verify_fails_closed_without_policy_or_on_policy_rejection(tmp_path):
    path = tmp_path / "ver_fail.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        _seed_asserted_fact(m)
        with pytest.raises(ValueError, match="verification_policy"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                     verifier="auditor")

        m.verification_policy = lambda req: {"approved": False, "reason": "needs two scanners"}
        with pytest.raises(ValueError, match="needs two scanners"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                     verifier="auditor")

        # Malformed policy return fails closed
        for bad in (None, {}, {"approved": "yes", "reason": "ok"}, {"approved": True, "reason": ""}):
            m.verification_policy = lambda req, b=bad: b
            with pytest.raises(ValueError):
                m.verify("host", "service", expected_revision=1,
                         evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}],
                         verifier="auditor")
        assert len(m.history("host", "service")) == 1
        assert m.retrieve()[0]["status"] == "asserted"


def test_verify_rejects_hypotheses_refuted_generated_cross_scope_and_stale_evidence(tmp_path):
    path = tmp_path / "ver_guards.db"
    with Memory(path, "B", completion=None, token_counter=len) as b:
        b.ingest("b1", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=20)

    with Memory(path, "A", completion=None, token_counter=len, verification_policy=_approve_all) as m:
        # Hypothesis cannot be verified
        m.ingest("h1", "banner hint", subject="host", origin="tool", observed_at=10)
        m.revise(change("h1", "banner hint", key="hyp", kind="hypothesis", status="tentative"))
        with pytest.raises(ValueError, match="hypothesis|asserted"):
            m.verify("host", "hyp", expected_revision=1,
                     evidence=[{"source_id": "h1", "quote": "banner hint"}], verifier="auditor")

        # Seed asserted fact at t=20
        m.ingest("old", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=5)
        _seed_asserted_fact(m, source_id="s1", text="Server: OldHTTP/1.0", observed_at=20)
        m.ingest("gen", "Server: OldHTTP/1.0", subject="host", origin="agent", observed_at=30)

        # Generated evidence rejected
        with pytest.raises(ValueError, match="generated|origin"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "gen", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")

        # Cross-namespace evidence rejected
        with pytest.raises(ValueError, match="scoped|snapshot"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "b1", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")

        # Strictly older evidence rejected
        with pytest.raises(ValueError, match="stale"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "old", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")

        # Refuted fact cannot be verified
        m.ingest("ref", "patched", subject="host", origin="tool", observed_at=30)
        m.revise(change("ref", "patched", kind="fact", status="refuted", text="patched", expected_revision=1))
        with pytest.raises(ValueError, match="asserted"):
            m.verify("host", "service", expected_revision=2,
                     evidence=[{"source_id": "ref", "quote": "patched"}], verifier="auditor")


def test_verified_fact_cannot_be_downgraded_to_asserted_but_can_be_refuted_by_newer_evidence(tmp_path):
    path = tmp_path / "ver_lifecycle.db"
    with Memory(path, "A", completion=None, token_counter=len, verification_policy=_approve_all) as m:
        _seed_asserted_fact(m, source_id="s1", text="Server: OldHTTP/1.0", observed_at=10)
        m.verify("host", "service", expected_revision=1,
                 evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")

        # Cannot downgrade verified -> asserted
        m.ingest("s2", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=20)
        downgrade = change("s2", "Server: OldHTTP/1.0", kind="fact", status="asserted",
                           text="Server: OldHTTP/1.0", expected_revision=2)
        with pytest.raises(ValueError, match="downgrade|verified"):
            m.revise(downgrade)
        m.completion = lambda req: response(req, [downgrade])
        with pytest.raises(ValueError, match="downgrade|verified"):
            m.process_pending()

        # Newer tool observation CAN refute verified fact
        m.ingest("s3", "Patched to SafeHTTP/2.0", subject="host", origin="tool", observed_at=30)
        refute = change("s3", "Patched to SafeHTTP/2.0", kind="fact", status="refuted",
                        text="Patched to SafeHTTP/2.0", expected_revision=2)
        m.revise(refute)
        assert m.retrieve()[0]["status"] == "refuted"
        assert [h["status"] for h in m.history("host", "service")] == ["asserted", "verified", "refuted"]


def test_verify_snapshot_conflict_and_atomic_rollback_and_erasure(tmp_path):
    path = tmp_path / "ver_tx.db"
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(
            path, "A", completion=None, token_counter=len) as b:
        _seed_asserted_fact(a, source_id="s1", text="Server: OldHTTP/1.0", observed_at=10)
        a.ingest("s2", "Patched", subject="host", origin="tool", observed_at=20)

        def concurrent_policy(req):
            b.revise(change("s2", "Patched", kind="fact", status="refuted", text="Patched", expected_revision=1))
            return {"approved": True, "reason": "ok"}

        a.verification_policy = concurrent_policy
        with pytest.raises(RuntimeError, match="snapshot"):
            a.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")
        assert a.retrieve()[0]["status"] == "refuted"

    # Rollback on SQL error + cleanup on erase_subject
    path2 = tmp_path / "ver_rollback.db"
    with Memory(path2, "A", completion=None, token_counter=len, verification_policy=_approve_all) as m:
        _seed_asserted_fact(m, source_id="s1", text="Server: OldHTTP/1.0", observed_at=10)
        m._db.execute("""CREATE TRIGGER fail_ver BEFORE INSERT ON verifications
                         BEGIN SELECT RAISE(ABORT, 'injected ver failure'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="injected ver failure"):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")
        assert len(m.history("host", "service")) == 1
        assert not m._db.in_transaction
        m._db.execute("DROP TRIGGER fail_ver")

        m.verify("host", "service", expected_revision=1,
                 evidence=[{"source_id": "s1", "quote": "Server: OldHTTP/1.0"}], verifier="auditor")
        report = m.erase_subject("host")
        assert report["deleted_verifications"] == 1
        assert m._db.execute("SELECT COUNT(*) FROM verifications").fetchone()[0] == 0
