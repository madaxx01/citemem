"""TDD tests for Slice 2: schema v5 indexes, N+1 elimination, targeted source lookups, and render efficiency."""
import json
import sqlite3
import pytest

from citemem import Memory
import citemem.context as ctx_mod
from test_embeddings import fixture_embedder_v1
from test_lifecycle_migrations import _create_legacy_v0_db
from test_memory import change, response


EXPECTED_V5_INDEXES = {
    "idx_sources_ns_seq",
    "idx_sources_ns_subject",
    "idx_sources_ns_observed",
    "idx_embeddings_ns_model",
    "idx_artifacts_ns_stale",
    "idx_artifacts_ns_subject",
}


def _index_names(db):
    return {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _trace_queries(memory):
    queries = []
    memory._db.set_trace_callback(queries.append)
    return queries


def test_schema_v5_creates_secondary_indexes_on_fresh_and_migrated_dbs(tmp_path):
    fresh = tmp_path / "fresh_v5.db"
    with Memory(fresh, "A", completion=None, token_counter=len) as m:
        assert m.schema_version >= 5
        assert EXPECTED_V5_INDEXES.issubset(_index_names(m._db))
        # Verify query planner actually uses the new indexes
        plan_src = " ".join(
            str(r["detail"]) for r in m._db.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM sources WHERE namespace='A' AND seq>0 ORDER BY seq"
            )
        )
        assert "idx_sources_ns_seq" in plan_src
        plan_emb = " ".join(
            str(r["detail"]) for r in m._db.execute(
                "EXPLAIN QUERY PLAN SELECT subject, key, revision, vector FROM embeddings "
                "WHERE namespace='A' AND model_name='v1'"
            )
        )
        assert "idx_embeddings_ns_model" in plan_emb

    # Legacy v0 upgrades cleanly to v5 with all indexes and data intact
    legacy = tmp_path / "legacy_v5.db"
    _create_legacy_v0_db(legacy)
    with Memory(legacy, "A", completion=None, token_counter=len) as m:
        assert m.schema_version >= 5
        assert EXPECTED_V5_INDEXES.issubset(_index_names(m._db))
        assert len(m.retrieve("OldHTTP")) == 1


def test_revise_and_verify_query_only_cited_sources_not_full_journal(tmp_path):
    path = tmp_path / "targeted_sources.db"
    approve = lambda req: {"approved": True, "reason": "ok"}
    with Memory(path, "A", completion=None, token_counter=len, verification_policy=approve) as m:
        for i in range(20):
            m.ingest(f"s{i}", f"Server: OldHTTP/{i}", subject="host", origin="tool", observed_at=10 + i)

        queries = _trace_queries(m)
        m.revise(change("s5", "Server: OldHTTP/5", kind="fact", status="asserted", text="Server: OldHTTP/5"))
        m._db.set_trace_callback(None)
        source_selects = [q for q in queries if "FROM sources" in q]
        assert source_selects
        assert all("source_id IN" in q for q in source_selects), source_selects

        queries = _trace_queries(m)
        m.verify(
            "host", "service", expected_revision=1,
            evidence=[{"source_id": "s6", "quote": "Server: OldHTTP/6"}],
            verifier="auditor",
        )
        m._db.set_trace_callback(None)
        source_selects = [q for q in queries if "FROM sources" in q]
        assert source_selects
        assert all("source_id IN" in q for q in source_selects), source_selects


def test_retrieve_and_history_avoid_n_plus_one_queries(tmp_path):
    path = tmp_path / "no_n_plus_1.db"
    approve = lambda req: {"approved": True, "reason": "ok"}
    with Memory(path, "A", completion=None, token_counter=len,
                verification_policy=approve, embedder=fixture_embedder_v1, embedder_name="v1") as m:
        for i in range(15):
            subj = f"host-{i:02d}"
            m.ingest(f"s{i}-1", f"Server: OldHTTP/{i}", subject=subj, origin="tool", observed_at=10 + i)
            m.revise(change(f"s{i}-1", f"Server: OldHTTP/{i}", subject=subj, key="svc",
                            kind="fact", status="asserted", text=f"Server: OldHTTP/{i}"))
            m.verify(subj, "svc", expected_revision=1,
                     evidence=[{"source_id": f"s{i}-1", "quote": f"Server: OldHTTP/{i}"}],
                     verifier="auditor")
        assert m.index_embeddings() == 15

        # Empty retrieve: should NOT fire 15 separate SELECT ... FROM verifications
        queries = _trace_queries(m)
        all_recs = m.retrieve()
        m._db.set_trace_callback(None)
        assert len(all_recs) == 15
        assert all(r["verification"]["verifier"] == "auditor" for r in all_recs)
        selects = [q for q in queries if q.lstrip().upper().startswith("SELECT")]
        assert len(selects) <= 2, f"Expected O(1) queries, got {len(selects)}: {selects}"

        # Lexical retrieve: should NOT fire 15 history() + 30 verification queries
        queries = _trace_queries(m)
        hits = m.retrieve("OldHTTP")
        m._db.set_trace_callback(None)
        assert len(hits) == 15
        selects = [q for q in queries if q.lstrip().upper().startswith("SELECT")]
        assert len(selects) <= 3, f"Expected O(1) queries, got {len(selects)}: {selects}"

        # Hybrid retrieve: bounded constant number of SQL SELECTs
        queries = _trace_queries(m)
        hyb = m.retrieve("OldHTTP", mode="hybrid")
        m._db.set_trace_callback(None)
        assert len(hyb) == 15
        selects = [q for q in queries if q.lstrip().upper().startswith("SELECT")]
        assert len(selects) <= 4, f"Expected O(1) queries, got {len(selects)}: {selects}"

        # History: single SELECT with LEFT JOIN verifications
        queries = _trace_queries(m)
        hist = m.history("host-00", "svc")
        m._db.set_trace_callback(None)
        assert len(hist) == 2 and hist[1]["verification"]["verifier"] == "auditor"
        selects = [q for q in queries if q.lstrip().upper().startswith("SELECT")]
        assert len(selects) == 1, f"Expected 1 query for history(), got {len(selects)}: {selects}"


def test_process_pending_and_summarize_filter_subjects_in_sql(tmp_path):
    path = tmp_path / "sql_subject_filter.db"

    def summarizer(req):
        return {
            "complete": True,
            "text": "profile",
            "based_on": [{"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                         for r in req["records"]],
        }

    with Memory(path, "A", completion=lambda req: response(req, []), token_counter=len,
                summarizer=summarizer) as m:
        for i in range(10):
            m.ingest(f"s{i}", f"banner {i}", subject=f"host-{i}", origin="tool", observed_at=10 + i)
            m.revise(change(f"s{i}", f"banner {i}", subject=f"host-{i}"))
        m.process_pending()

        # New source only for host-0 -> process_pending SQL should filter by subject
        m.ingest("new0", "probe", subject="host-0", origin="tool", observed_at=100)
        queries = _trace_queries(m)
        assert m.process_pending() == 1
        m._db.set_trace_callback(None)
        rev_selects = [q for q in queries if "FROM revisions" in q]
        assert rev_selects and any("subject IN" in q or "subject=?" in q or "subject =" in q for q in rev_selects), rev_selects

        # summarize(subject="host-0") should filter by subject in SQL
        queries = _trace_queries(m)
        art = m.summarize(subject="host-0")
        m._db.set_trace_callback(None)
        assert art["subject"] == "host-0"
        rev_selects = [q for q in queries if "FROM revisions" in q]
        assert rev_selects and any("subject IN" in q or "subject=?" in q or "subject =" in q for q in rev_selects), rev_selects


def test_context_render_pre_serializes_records_linearly(monkeypatch):
    records = [{"subject": f"h{i}", "key": "k", "text": f"record {i}", "revision": 1} for i in range(25)]
    metadata = dict(
        namespace="A", checkpoint=0, pending=0,
        latest_source_observed_at=None, counter="len",
        latest_consumed_source_observed_at=None, derived_artifacts=[],
    )
    calls = 0
    real_dumps = json.dumps

    def counting_dumps(*args, **kwargs):
        nonlocal calls
        calls += 1
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(ctx_mod.json, "dumps", counting_dumps)
    # Tight budget forces iterating down through all 25 record prefixes
    result = ctx_mod.render(records, metadata, budget=0, counter=len)
    assert result["metadata_omitted"] is True
    # O(N) serialization: 25 pre-serialized records + 26 metadata headers = 51 calls
    # (Without pre-serialization, 25*26/2 + 26 = 351 calls!)
    assert calls <= 60, f"Expected linear json.dumps calls (<=60), got {calls}"
