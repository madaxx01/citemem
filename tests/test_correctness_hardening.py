"""TDD regression tests for Slice 1 correctness and edge-case hardening."""
import pytest

from citemem import Memory
from test_embeddings import fixture_embedder_v1
from test_memory import change, response


def _summarizer(req):
    deps = [
        {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
        for r in req["records"]
    ]
    return {
        "complete": True,
        "text": "SUMMARY: " + "; ".join(f"{r['subject']}={r['text']}" for r in req["records"]),
        "based_on": deps,
    }


def test_index_and_reindex_skip_concurrently_superseded_revisions(tmp_path):
    path = tmp_path / "emb_race.db"
    with Memory(path, "A", completion=None, token_counter=len,
                embedder=fixture_embedder_v1, embedder_name="v1") as a, Memory(
            path, "A", completion=None, token_counter=len,
            embedder=fixture_embedder_v1, embedder_name="v1") as b:
        a.ingest("s1", "Reverse proxy exposed", subject="host", origin="tool", observed_at=10)
        a.revise(change("s1", "Reverse proxy exposed", text="Reverse proxy exposed"))

        def racing_embedder_index(text):
            b.ingest("s2", "OpenSSH port22", subject="host", origin="tool", observed_at=20)
            b.revise(change("s2", "OpenSSH port22", text="OpenSSH port22",
                            status="refuted", expected_revision=1))
            return fixture_embedder_v1(text)

        a.embedder = racing_embedder_index
        assert a.index_embeddings() == 0
        assert a._db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0

        # Now rev 2 is current; race it to rev 3 during reindex_embeddings()
        def racing_embedder_reindex(text):
            b.ingest("s3", "Postgres database", subject="host", origin="tool", observed_at=30)
            b.revise(change("s3", "Postgres database", text="Postgres database",
                            status="tentative", expected_revision=2))
            return fixture_embedder_v1(text)

        a.embedder = racing_embedder_reindex
        report = a.reindex_embeddings()
        assert report["indexed"] == 0
        assert report["pruned_superseded"] == 0
        assert a._db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0


def test_context_stale_artifacts_respect_include_artifacts_and_query_scope(tmp_path):
    path = tmp_path / "ctx_stale.db"
    with Memory(path, "A", completion=lambda req: response(req, []), token_counter=len,
                summarizer=_summarizer) as m:
        m.ingest("s1", "Server: OldHTTP", subject="host-1", origin="tool", observed_at=10)
        m.revise(change("s1", "Server: OldHTTP", subject="host-1", text="OldHTTP banner"))
        m.ingest("s2", "Server: Nginx", subject="host-2", origin="tool", observed_at=12)
        m.revise(change("s2", "Server: Nginx", subject="host-2", text="Nginx banner"))
        m.process_pending()

        m.summarize(subject="host-1")
        m.summarize(subject="host-2")

        # Invalidate ONLY host-1's profile
        m.ingest("s3", "OldHTTP patched", subject="host-1", origin="tool", observed_at=20)
        m.revise(change("s3", "OldHTTP patched", subject="host-1",
                        text="OldHTTP patched", status="refuted", expected_revision=1))
        m.process_pending()

        # Unrelated query for host-2 must NOT be degraded by host-1's stale profile
        ctx_host2 = m.context("Nginx", budget=5000)
        assert ctx_host2["degraded"] is False
        assert ctx_host2["stale_artifacts"] == 0
        assert ctx_host2["omitted_artifacts"] == 0
        assert [a["artifact_key"] for a in ctx_host2["derived_artifacts"]] == ["host-2"]

        # Explicitly excluding artifacts must NOT mark context degraded for stale artifacts
        ctx_no_art = m.context("OldHTTP", budget=5000, include_artifacts=False)
        assert ctx_no_art["degraded"] is False
        assert ctx_no_art["stale_artifacts"] == 0
        assert ctx_no_art["omitted_artifacts"] == 0

        # Query matching host-1 with include_artifacts=True reports stale_artifacts == 1
        ctx_host1 = m.context("OldHTTP", budget=5000, include_artifacts=True)
        assert ctx_host1["degraded"] is True
        assert ctx_host1["stale_artifacts"] == 1
        assert ctx_host1["omitted_artifacts"] == 0
        assert ctx_host1["derived_artifacts"] == []

        # Tight budget dropping fresh artifact reports omitted_artifacts == 1
        tight_budget = len(m.context("Nginx", budget=5000, include_artifacts=False)["text"])
        tight = m.context("Nginx", budget=tight_budget)
        assert tight["omitted"] == 0
        assert tight["omitted_artifacts"] == 1
        assert tight["stale_artifacts"] == 0
        assert tight["degraded"] is True

        # Budget 0 (metadata_omitted) still exposes omitted_artifacts and stale_artifacts
        zero = m.context("Nginx", budget=0)
        assert zero["metadata_omitted"] is True
        assert zero["omitted_artifacts"] == 1
        assert zero["stale_artifacts"] == 0


def test_hybrid_zero_weight_semantic_empty_query_and_input_validation(tmp_path):
    path = tmp_path / "retrieval_edges.db"
    with Memory(path, "A", completion=None, token_counter=len,
                embedder=fixture_embedder_v1, embedder_name="v1") as m:
        m.ingest("s1", "Reverse proxy patched", subject="host-web", origin="tool", observed_at=10)
        m.revise(change("s1", "Reverse proxy patched", subject="host-web", key="web",
                        text="Reverse proxy patched"))
        assert m.index_embeddings() == 1

        # Add unindexed Postgres record
        m.ingest("s2", "Postgres database exposed", subject="host-db", origin="tool", observed_at=20)
        m.revise(change("s2", "Postgres database exposed", subject="host-db", key="db",
                        text="Postgres database exposed"))

        # semantic_weight=0.0 means 100% lexical: semantic-only match must NOT return with score 0.0
        assert m.retrieve("gateway", mode="hybrid", semantic_weight=0.0) == []

        # semantic_weight=1.0 means 100% semantic: lexical-only unindexed match must NOT return with score 0.0
        assert m.retrieve("Postgres", mode="hybrid", semantic_weight=1.0) == []

        # Empty/whitespace query in semantic mode fails closed
        for empty in ("", "   "):
            with pytest.raises(ValueError, match="query"):
                m.retrieve(empty, mode="semantic")
            with pytest.raises(ValueError, match="query"):
                m.context(empty, mode="semantic")

        # Non-string query raises ValueError (not AttributeError)
        for bad_query in (None, 123, ["OldHTTP"]):
            with pytest.raises(ValueError, match="query"):
                m.retrieve(bad_query)
            with pytest.raises(ValueError, match="query"):
                m.context(bad_query)

        # Non-bool include_artifacts raises ValueError
        for bad_flag in ("yes", 1, None):
            with pytest.raises(ValueError, match="include_artifacts"):
                m.context("proxy", include_artifacts=bad_flag)

        # context() inside active transaction fails closed before calling embedder
        called = []
        m.embedder = lambda text: (called.append(text), fixture_embedder_v1(text))[1]
        m._db.execute("BEGIN")
        try:
            with pytest.raises(RuntimeError, match="transaction"):
                m.context("gateway", mode="semantic")
            with pytest.raises(RuntimeError, match="transaction"):
                m.context("proxy", mode="lexical")
            assert called == []
        finally:
            m._db.rollback()


def test_duplicate_evidence_entries_rejected_across_all_paths(tmp_path):
    path = tmp_path / "dup_ev.db"
    approve = lambda req: {"approved": True, "reason": "ok"}
    with Memory(path, "A", completion=None, token_counter=len, verification_policy=approve) as m:
        m.ingest("s1", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=10)
        dup_change = change(
            kind="fact", status="asserted", text="Server: OldHTTP/1.0",
            evidence=[
                {"source_id": "s1", "quote": "Server: OldHTTP/1.0"},
                {"source_id": "s1", "quote": "Server: OldHTTP/1.0"},
            ],
        )
        with pytest.raises(ValueError, match="duplicate"):
            m.revise(dup_change)

        m.completion = lambda req: response(req, [dup_change])
        with pytest.raises(ValueError, match="duplicate"):
            m.process_pending()

        # Distinct quotes from the same source remain allowed
        distinct_change = change(
            kind="fact", status="asserted", text="Server: OldHTTP/1.0",
            evidence=[
                {"source_id": "s1", "quote": "Server: OldHTTP/1.0"},
                {"source_id": "s1", "quote": "OldHTTP/1.0"},
            ],
        )
        m.revise(distinct_change)

        # Duplicate evidence rejected in verify()
        with pytest.raises(ValueError, match="duplicate"):
            m.verify(
                "host", "service", expected_revision=1,
                evidence=[
                    {"source_id": "s1", "quote": "Server: OldHTTP/1.0"},
                    {"source_id": "s1", "quote": "Server: OldHTTP/1.0"},
                ],
                verifier="auditor",
            )


def test_pruned_referenced_source_id_cannot_be_reingested(tmp_path):
    path = tmp_path / "prune_reingest.db"
    with Memory(path, "A", completion=lambda req: response(req, []), token_counter=len) as m:
        m.ingest("s1", "Server: OldHTTP/1.0", subject="host", origin="tool", observed_at=10)
        m.revise(change("s1", "Server: OldHTTP/1.0", text="Server: OldHTTP/1.0",
                        kind="fact", status="asserted"))
        m.process_pending()

        pruned = m.prune_sources(before_observed_at=20, keep_referenced=False)
        assert pruned["deleted_sources"] == 1
        assert m.sources() == []

        # Re-ingesting a source_id still referenced by revision provenance must fail closed
        with pytest.raises(ValueError, match="collision|provenance"):
            m.ingest("s1", "Tampered replacement text", subject="host", origin="tool", observed_at=50)
        assert m.sources() == []
