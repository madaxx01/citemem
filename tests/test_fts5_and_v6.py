"""Tests for schema v6 SQLite FTS5 trigram lexical prefiltering and exact parity."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sqlite3
import pytest

from citemem import AsyncMemory, Memory, SCHEMA_VERSION
from test_lifecycle_migrations import _create_legacy_v0_db
from test_memory import change


def _create_v5_db_with_data(path: Path) -> None:
    """Create a schema v5 database (pre-FTS5) with existing revisions to verify v5->v6 backfill."""
    with Memory(path, "A", token_counter=len) as m:
        m.ingest("s1", "We live in Seattle near Green Lake.", subject="user:alex", origin="user", observed_at=10)
        m.revise({
            "key": "city",
            "subject": "user:alex",
            "text": "We live in Seattle",
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 0,
            "evidence": [{"source_id": "s1", "quote": "We live in Seattle"}],
        })
        m.ingest("s2", "We moved to Portland last month.", subject="user:alex", origin="user", observed_at=20)
        m.revise({
            "key": "city",
            "subject": "user:alex",
            "text": "We moved to Portland last month",
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 1,
            "evidence": [{"source_id": "s2", "quote": "We moved to Portland last month"}],
        })
    # Downgrade DB on disk to v5 (no revisions_fts) so reopening exercises _migrate_v6 backfill
    db = sqlite3.connect(path)
    try:
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_ai")
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_ad")
        db.execute("DROP TRIGGER IF EXISTS revisions_fts_au")
        db.execute("DROP TABLE IF EXISTS revisions_fts")
        db.execute("PRAGMA user_version = 5")
        db.commit()
    finally:
        db.close()


def test_schema_v6_enables_fts5_on_fresh_and_migrated_dbs(tmp_path):
    fresh = tmp_path / "fresh_v6.db"
    with Memory(fresh, "A", token_counter=len) as m:
        assert m.schema_version == SCHEMA_VERSION == 6
        assert m.fts5_enabled is True

    # v5 -> v6 migration backfills existing revisions into FTS5
    v5 = tmp_path / "from_v5.db"
    _create_v5_db_with_data(v5)
    with Memory(v5, "A", token_counter=len) as m:
        assert m.schema_version == 6
        assert m.fts5_enabled is True
        # Historical term "Seattle" resolves via FTS5 to current revision ("Portland")
        hits = m.retrieve("Seattle")
        assert len(hits) == 1
        assert hits[0]["revision"] == 2
        assert "Portland" in hits[0]["text"]

    # v0 -> v6 full legacy migration chain
    legacy = tmp_path / "from_v0.db"
    _create_legacy_v0_db(legacy)
    with Memory(legacy, "A", token_counter=len) as m:
        assert m.schema_version == 6
        assert m.fts5_enabled is True
        assert len(m.retrieve("OldHTTP")) == 1


def test_fts5_exact_parity_with_full_scan_across_edge_cases(tmp_path):
    path = tmp_path / "parity.db"
    with Memory(path, "ns:alpha", token_counter=len) as a, Memory(path, "ns:beta", token_counter=len) as b:
        assert a.fts5_enabled is True

        samples = [
            ("u1", "host:edge-01", "svc", 'TLS "strict" mode on api-hooks.acme.example (C++20)'),
            ("u2", "user:rene", "cafe", "Favorite spot is Café München near 東京駅"),
            ("u3", "user:alex", "lang", "Go and Rust backend services on port 22"),
            ("u4", "user:alex", "note", "Simple punctuation test: foo/bar_baz?x=1&y=2"),
        ]
        for idx, (sid, subj, key, text) in enumerate(samples, start=1):
            a.ingest(sid, text, subject=subj, origin="user", observed_at=100 + idx)
            a.revise({
                "key": key,
                "subject": subj,
                "text": text,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": sid, "quote": text}],
            })

        # Add a same-keyword record in namespace B to ensure namespace isolation
        b.ingest("b1", "host:edge-01", subject="host:edge-01", origin="user", observed_at=100)
        b.revise({
            "key": "svc",
            "subject": "host:edge-01",
            "text": "host:edge-01",
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 0,
            "evidence": [{"source_id": "b1", "quote": "host:edge-01"}],
        })

        queries = [
            "",
            "api-hooks",
            '"strict"',
            "c++20",
            "go",             # <3 chars fallback
            "22",             # <3 chars fallback
            "go rust",        # mixed <3 and >=3 chars
            "café",           # non-ASCII fallback
            "münchen",        # non-ASCII casefold
            "東京",            # CJK
            "foo/bar_baz",
            "host:edge-01",
            "nonexistent-term-xyz",
        ]
        for q in queries:
            a._has_fts5 = True
            fts_res = a.retrieve(q)
            a._has_fts5 = False
            scan_res = a.retrieve(q)
            assert fts_res == scan_res, f"Parity mismatch for query {q!r}"

        # Namespace B must not see Namespace A's records
        assert len(b.retrieve("api-hooks")) == 0
        assert len(b.retrieve("host:edge-01")) == 1


def test_fts5_stays_consistent_across_erase_subject_and_vacuum(tmp_path):
    path = tmp_path / "vacuum_fts.db"
    with Memory(path, "A", token_counter=len) as m:
        assert m.fts5_enabled is True
        for i in range(1, 7):
            subj = f"subj:{i}"
            txt = f"Unique marker token_{i:03d} for subject {i}"
            m.ingest(f"s{i}", txt, subject=subj, origin="user", observed_at=100 + i)
            m.revise({
                "key": "k",
                "subject": subj,
                "text": txt,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": f"s{i}", "quote": txt}],
            })

        # Erase early subjects so VACUUM compacts and renumbers implicit rowids
        m.erase_subject("subj:1")
        m.erase_subject("subj:2")
        m.erase_subject("subj:3")
        m.vacuum()

        assert m.retrieve("token_001") == []
        assert m.retrieve("token_002") == []
        for i in (4, 5, 6):
            hits = m.retrieve(f"token_{i:03d}")
            assert len(hits) == 1
            assert hits[0]["subject"] == f"subj:{i}"

        # Erase entire namespace clears FTS5 cleanly
        m.erase_namespace()
        assert m.retrieve("token_004") == []


def test_fts5_uses_match_query_at_scale_and_falls_back_when_absent(tmp_path):
    path = tmp_path / "scale.db"
    with Memory(path, "A", token_counter=len) as m:
        assert m.fts5_enabled is True
        for i in range(400):
            subj = f"item:{i:04d}"
            txt = f"Background record #{i:04d} with routine telemetry payload"
            if i == 257:
                txt = "Needle record: rare-crimson-falcon spotted in Portland"
            m.ingest(f"s{i}", txt, subject=subj, origin="tool", observed_at=1000 + i)
            m.revise({
                "key": "log",
                "subject": subj,
                "text": txt,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": f"s{i}", "quote": txt}],
            })

        traced: list[str] = []
        m._db.set_trace_callback(traced.append)
        hits = m.retrieve("crimson-falcon")
        m._db.set_trace_callback(None)
        assert len(hits) == 1
        assert hits[0]["subject"] == "item:0257"
        assert any("revisions_fts MATCH" in sql for sql in traced), traced

        # Simulate SQLite build without FTS5 table -> transparent fallback
        m._db.execute("DROP TRIGGER IF EXISTS revisions_fts_ai")
        m._db.execute("DROP TRIGGER IF EXISTS revisions_fts_ad")
        m._db.execute("DROP TRIGGER IF EXISTS revisions_fts_au")
        m._db.execute("DROP TABLE IF EXISTS revisions_fts")

    with Memory(path, "A", token_counter=len) as m2:
        assert m2.fts5_enabled is False
        hits2 = m2.retrieve("crimson-falcon")
        assert len(hits2) == 1
        assert hits2[0]["subject"] == "item:0257"


def test_async_memory_exposes_fts5_enabled(tmp_path):
    async def run():
        async with AsyncMemory(tmp_path / "async_fts.db", "A", token_counter=len) as mem:
            assert await mem.schema_version() == SCHEMA_VERSION == 6
            assert await mem.fts5_enabled() is True

    asyncio.run(run())
