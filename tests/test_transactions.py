import sqlite3
import pytest
from citemem import Memory
from test_memory import change, response
from test_revisions import seed


def test_two_connection_checkpoint_cas_with_empty_changes(tmp_path):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(path, "A", completion=lambda req: response(req, []), token_counter=len) as b:
        a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        def provider(req):
            assert not a._db.in_transaction
            assert b.process_pending() == 1
            b.ingest("s2", "new", subject="host", origin="tool", observed_at=20)
            assert b.process_pending() == 1
            return response(req, [])
        a.completion = provider
        with pytest.raises(RuntimeError, match="snapshot"):
            a.process_pending()
        assert a.checkpoint == 2
        assert a.retrieve() == []


def test_explicit_revision_invalidates_inflight_snapshot(tmp_path):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(path, "A", completion=None, token_counter=len) as b:
        seed(a)
        a.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
        def provider(req):
            b.revise(change("s2", "patched", expected_revision=1, status="refuted"))
            return response(req, [])
        a.completion = provider
        with pytest.raises(RuntimeError, match="snapshot"):
            a.process_pending()
        assert a.checkpoint == 1
        assert a.retrieve()[0]["status"] == "refuted"


def test_sql_failure_rolls_back_revision_history_and_checkpoint(tmp_path):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=lambda req: response(req, [change()]), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        with sqlite3.connect(path) as fault:
            fault.execute("CREATE TRIGGER injected_failure BEFORE UPDATE ON scopes BEGIN SELECT RAISE(ABORT, 'injected SQL failure'); END")
        with pytest.raises(sqlite3.DatabaseError, match="injected SQL failure"):
            m.process_pending()
        assert m.checkpoint == 0
        assert m.history("host", "service") == []
        assert not m._db.in_transaction
        with sqlite3.connect(path) as fault:
            fault.execute("DROP TRIGGER injected_failure")
        assert m.process_pending() == 1


def test_provider_cannot_mutate_evidence_snapshot(tmp_path):
    def provider(req):
        req["new_sources"][0]["text"] = "fabricated"
        return response(req, [change(quote="fabricated")])
    with Memory(tmp_path / "m.db", "A", completion=provider, token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        with pytest.raises(ValueError, match="quote"):
            m.process_pending()
        assert m.checkpoint == 0


def test_append_during_inference_remains_pending(tmp_path):
    path = tmp_path / "m.db"
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(path, "A", completion=None, token_counter=len) as b:
        a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        def provider(req):
            b.ingest("s2", "new", subject="host", origin="tool", observed_at=20)
            return response(req, [change()])
        a.completion = provider
        assert a.process_pending() == 1
        assert a.checkpoint == 1
