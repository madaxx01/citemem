"""Tests for versioned SQLite schema migrations and operational lifecycle."""
import sqlite3
import pytest

from citemem import Memory
from test_memory import change, response


def _create_legacy_v0_db(path):
    """Build an authentic 0.1.0 v0 database (PRAGMA user_version = 0) with data."""
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE scopes (
            namespace TEXT PRIMARY KEY, checkpoint INTEGER NOT NULL DEFAULT 0,
            generation INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE sources (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            namespace TEXT NOT NULL, source_id TEXT NOT NULL,
            text TEXT NOT NULL, subject TEXT NOT NULL, origin TEXT NOT NULL,
            observed_at REAL NOT NULL,
            UNIQUE(namespace, source_id)
        );
        CREATE TABLE revisions (
            namespace TEXT NOT NULL, subject TEXT NOT NULL, key TEXT NOT NULL,
            revision INTEGER NOT NULL, text TEXT NOT NULL,
            kind TEXT NOT NULL, status TEXT NOT NULL, observed_at REAL NOT NULL,
            evidence TEXT NOT NULL,
            PRIMARY KEY(namespace, subject, key, revision)
        );
        INSERT INTO scopes(namespace, checkpoint, generation) VALUES ('A', 1, 1);
        INSERT INTO sources(namespace, source_id, text, subject, origin, observed_at)
            VALUES ('A', 's1', 'Server: OldHTTP', 'host', 'tool', 10.0);
        INSERT INTO revisions VALUES (
            'A', 'host', 'service', 1, 'OldHTTP may be vulnerable',
            'hypothesis', 'tentative', 10.0,
            '[{"source_id": "s1", "quote": "Server: OldHTTP", "origin": "tool", "observed_at": 10.0, "seq": 1}]'
        );
        PRAGMA user_version = 0;
    """)
    conn.commit()
    conn.close()


def test_fresh_database_sets_schema_version(tmp_path):
    path = tmp_path / "fresh.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        assert isinstance(m.schema_version, int)
        assert m.schema_version >= 1
        assert m._db.execute("PRAGMA user_version").fetchone()[0] == m.schema_version


def test_legacy_v0_database_upgrades_without_data_loss(tmp_path):
    path = tmp_path / "legacy.db"
    _create_legacy_v0_db(path)
    with Memory(path, "A", completion=None, token_counter=len) as m:
        assert m.schema_version >= 1
        assert m.checkpoint == 1
        assert len(m.sources()) == 1
        records = m.retrieve("OldHTTP")
        assert len(records) == 1
        assert records[0]["text"] == "OldHTTP may be vulnerable"
        assert m.history("host", "service")[0]["evidence"][0]["source_id"] == "s1"


def test_future_schema_version_fails_closed(tmp_path):
    path = tmp_path / "future.db"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA user_version = 999")
    with pytest.raises(ValueError, match="schema version"):
        Memory(path, "A", completion=None, token_counter=len)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 999


def test_erase_subject_is_scoped_atomic_and_invalidates_inflight_snapshots(tmp_path):
    path = tmp_path / "erase.db"
    with Memory(path, "A", completion=None, token_counter=len) as a, Memory(
            path, "B", completion=None, token_counter=len) as b:
        a.ingest("s1", "Server: OldHTTP", subject="host-1", origin="tool", observed_at=10)
        a.ingest("s2", "Server: Nginx", subject="host-2", origin="tool", observed_at=15)
        a.revise(change("s1", "Server: OldHTTP", subject="host-1"))
        a.revise(change("s2", "Server: Nginx", subject="host-2", text="Nginx observed"))
        b.ingest("s1", "Server: OldHTTP", subject="host-1", origin="tool", observed_at=10)
        b.revise(change("s1", "Server: OldHTTP", subject="host-1"))

        report = a.erase_subject("host-1")
        assert report["namespace"] == "A"
        assert report["subject"] == "host-1"
        assert report["deleted_sources"] == 1
        assert report["deleted_revisions"] == 1

        # host-1 gone in A, host-2 intact in A, host-1 intact in B
        assert a.history("host-1", "service") == []
        assert [s["subject"] for s in a.sources()] == ["host-2"]
        assert [r["subject"] for r in a.retrieve()] == ["host-2"]
        assert len(b.history("host-1", "service")) == 1
        assert len(b.sources()) == 1

    # Concurrent snapshot conflict on erase_subject
    with Memory(path, "A", completion=None, token_counter=len) as reader, Memory(
            path, "A", completion=None, token_counter=len) as eraser:
        reader.ingest("s3", "pending", subject="host-2", origin="tool", observed_at=20)
        def provider(req):
            eraser.erase_subject("host-2")
            return response(req, [])
        reader.completion = provider
        with pytest.raises(RuntimeError, match="snapshot"):
            reader.process_pending()


def test_erase_subject_rejects_empty_and_rolls_back_on_sql_error(tmp_path):
    path = tmp_path / "erase_err.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        with pytest.raises(ValueError, match="subject"):
            m.erase_subject("   ")
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        m.revise(change())
        m._db.execute("""CREATE TRIGGER fail_erase BEFORE UPDATE ON scopes
                         BEGIN SELECT RAISE(ABORT, 'injected erase failure'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="injected erase failure"):
            m.erase_subject("host")
        assert len(m.sources()) == 1
        assert len(m.history("host", "service")) == 1
        assert not m._db.in_transaction


def test_erase_namespace_clears_only_target_scope_and_resets_checkpoint(tmp_path):
    path = tmp_path / "ns_erase.db"
    with Memory(path, "A", completion=lambda req: response(req, [change()]), token_counter=len) as a, Memory(
            path, "B", completion=lambda req: response(req, [change()]), token_counter=len) as b:
        a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        a.process_pending()
        b.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        b.process_pending()

        report = a.erase_namespace()
        assert report["namespace"] == "A"
        assert report["deleted_sources"] == 1
        assert report["deleted_revisions"] == 1
        assert a.checkpoint == 0
        assert a.sources() == []
        assert a.retrieve() == []
        # Namespace B completely untouched
        assert b.checkpoint == 2
        assert len(b.sources()) == 1
        assert len(b.retrieve()) == 1


def test_prune_sources_respects_checkpoint_provenance_and_scope(tmp_path):
    path = tmp_path / "prune.db"
    with Memory(path, "A", completion=lambda req: response(req, []), token_counter=len) as a, Memory(
            path, "B", completion=lambda req: response(req, []), token_counter=len) as b:
        a.ingest("s1", "referenced banner", subject="host", origin="tool", observed_at=10)
        a.ingest("s2", "unreferenced noise", subject="host", origin="tool", observed_at=20)
        a.revise(change("s1", "referenced banner"))
        a.process_pending()  # consumes s1 and s2
        a.ingest("s3", "pending old", subject="host", origin="tool", observed_at=15)  # unconsumed!
        b.ingest("s2", "B old noise", subject="host", origin="tool", observed_at=10)
        b.process_pending()

        # Invalid timestamp fails before SQL
        with pytest.raises(ValueError, match="before_observed_at"):
            a.prune_sources(before_observed_at=float("nan"))
        with pytest.raises(ValueError, match="keep_referenced"):
            a.prune_sources(before_observed_at=100, keep_referenced="yes")

        # Default keep_referenced=True deletes only consumed unreferenced s2
        r1 = a.prune_sources(before_observed_at=25)
        assert r1["deleted_sources"] == 1
        assert r1["skipped_referenced"] == 1
        assert r1["skipped_pending"] == 1
        assert [s["source_id"] for s in a.sources()] == ["s1", "s3"]
        # B untouched
        assert len(b.sources()) == 1

        # Explicit keep_referenced=False can delete consumed referenced s1, still preserving pending s3
        r2 = a.prune_sources(before_observed_at=25, keep_referenced=False)
        assert r2["deleted_sources"] == 1
        assert r2["skipped_referenced"] == 0
        assert r2["skipped_pending"] == 1
        assert [s["source_id"] for s in a.sources()] == ["s3"]

        # Vacuum works outside transaction and fails inside transaction
        a.vacuum()
        a._db.execute("BEGIN")
        try:
            with pytest.raises(RuntimeError, match="transaction"):
                a.vacuum()
        finally:
            a._db.rollback()
