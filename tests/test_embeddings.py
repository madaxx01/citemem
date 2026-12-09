"""Tests for semantic/hybrid retrieval, vector persistence, and embedder migration (Slice 4)."""
import sqlite3
import pytest

from citemem import Memory
from test_memory import change, response


# Deterministic offline bag-of-concepts fixture embedder (NOT a real embedding model).
CONCEPTS_V1 = {
    "proxy": (1.0, 0.0, 0.0),
    "gateway": (0.95, 0.1, 0.0),
    "reverse": (0.9, 0.1, 0.0),
    "patched": (0.8, 0.4, 0.0),
    "ssh": (0.0, 1.0, 0.0),
    "openssh": (0.0, 1.0, 0.0),
    "port22": (0.0, 0.9, 0.0),
    "database": (0.0, 0.0, 1.0),
    "postgres": (0.0, 0.0, 0.95),
    "sql": (0.0, 0.0, 0.9),
}


def fixture_embedder_v1(text):
    tokens = text.casefold().replace(":", " ").replace("/", " ").replace("-", " ").split()
    vec = [0.0, 0.0, 0.0]
    for tok in tokens:
        if tok in CONCEPTS_V1:
            c = CONCEPTS_V1[tok]
            vec[0] += c[0]
            vec[1] += c[1]
            vec[2] += c[2]
    return vec


def fixture_embedder_v2_4d(text):
    base = fixture_embedder_v1(text)
    return [base[0], base[1], base[2], 0.25 if any(base) else 0.0]


def test_semantic_and_hybrid_retrieval_rank_current_scoped_records(tmp_path):
    path = tmp_path / "emb.db"
    calls = []

    def tracked_embedder(text):
        assert not a._db.in_transaction
        calls.append(text)
        return fixture_embedder_v1(text)

    with Memory(path, "A", completion=None, token_counter=len,
                embedder=tracked_embedder, embedder_name="fixture-v1") as a, Memory(
            path, "B", completion=None, token_counter=len,
            embedder=fixture_embedder_v1, embedder_name="fixture-v1") as b:
        assert a.schema_version >= 4
        a.ingest("s1", "Reverse proxy is patched", subject="host-web", origin="tool", observed_at=10)
        a.revise(change("s1", "Reverse proxy is patched", subject="host-web", key="web",
                        text="Reverse proxy is patched"))
        a.ingest("s2", "OpenSSH listening on port22", subject="host-ssh", origin="tool", observed_at=20)
        a.revise(change("s2", "OpenSSH listening on port22", subject="host-ssh", key="ssh",
                        text="OpenSSH listening on port22"))
        a.ingest("s3", "Postgres database exposed", subject="host-db", origin="tool", observed_at=30)
        a.revise(change("s3", "Postgres database exposed", subject="host-db", key="db",
                        text="Postgres database exposed"))

        b.ingest("b1", "Gateway proxy in B", subject="host-b", origin="tool", observed_at=40)
        b.revise(change("b1", "Gateway proxy in B", subject="host-b", key="web",
                        text="Gateway proxy in B"))
        assert b.index_embeddings() == 1

        status_before = a.embedding_status()
        assert status_before == {
            "namespace": "A",
            "model_name": "fixture-v1",
            "current_records": 3,
            "indexed_current": 0,
            "pending_current": 3,
            "other_models": [],
        }

        assert a.index_embeddings() == 3
        assert a.index_embeddings() == 0  # idempotent when caught up
        assert a.embedding_status()["pending_current"] == 0

        # Lexical search for "gateway" finds nothing (no literal substring)
        assert a.retrieve("gateway", mode="lexical") == []

        # Semantic search for "gateway" ranks host-web (proxy) first and NEVER returns namespace B!
        sem = a.retrieve("gateway", mode="semantic")
        assert sem[0]["subject"] == "host-web"
        assert all(r["namespace"] == "A" for r in sem)
        # min_score filters out low-similarity tangential matches (host-ssh)
        strong = a.retrieve("gateway", mode="semantic", min_score=0.5)
        assert [r["subject"] for r in strong] == ["host-web"]

        # Hybrid search combines lexical historical matching + semantic similarity
        hyb = a.retrieve("gateway", mode="hybrid", semantic_weight=0.5, min_score=0.25)
        assert [r["subject"] for r in hyb] == ["host-web"]

        # Context supports semantic & hybrid modes with embedder called outside tx
        ctx = a.context("sql", budget=3000, mode="semantic")
        assert "Postgres database exposed" in ctx["text"]
        assert "OpenSSH" not in ctx["text"]
        assert ctx["count"] == len(ctx["text"]) <= 3000


def test_superseded_revisions_are_never_returned_by_semantic_search(tmp_path):
    path = tmp_path / "emb_sup.db"
    with Memory(path, "A", completion=None, token_counter=len,
                embedder=fixture_embedder_v1, embedder_name="fixture-v1") as m:
        m.ingest("s1", "Postgres database running", subject="host", origin="tool", observed_at=10)
        m.revise(change("s1", "Postgres database running", text="Postgres database running"))
        assert m.index_embeddings() == 1
        assert len(m.retrieve("sql", mode="semantic")) == 1

        # Revise the same identity to SSH — old Postgres revision is superseded!
        m.ingest("s2", "Actually OpenSSH on port22", subject="host", origin="tool", observed_at=20)
        m.revise(change("s2", "Actually OpenSSH on port22", text="Actually OpenSSH on port22",
                        status="refuted", expected_revision=1))
        assert m.embedding_status()["pending_current"] == 1
        # Even before re-indexing, semantic search MUST NOT surface superseded revision 1!
        assert m.retrieve("sql", mode="semantic") == []

        assert m.index_embeddings() == 1
        assert m.retrieve("sql", mode="semantic") == []
        res = m.retrieve("ssh", mode="semantic")
        assert len(res) == 1 and res[0]["revision"] == 2 and res[0]["status"] == "refuted"

        # Hybrid mode STILL finds the current conclusion via historical lexical wording ("Postgres")!
        hyb = m.retrieve("Postgres", mode="hybrid")
        assert len(hyb) == 1 and hyb[0]["revision"] == 2 and hyb[0]["status"] == "refuted"


def test_embedder_model_migration_and_dimension_validation(tmp_path):
    path = tmp_path / "emb_mig.db"
    with Memory(path, "A", completion=None, token_counter=len,
                embedder=fixture_embedder_v1, embedder_name="fixture-v1") as m:
        m.ingest("s1", "Reverse proxy patched", subject="host", origin="tool", observed_at=10)
        m.revise(change("s1", "Reverse proxy patched", text="Reverse proxy patched"))
        assert m.index_embeddings() == 1

    # Reopen with a new 4D embedder model name -> cleanly reports pending + other_models
    with Memory(path, "A", completion=None, token_counter=len,
                embedder=fixture_embedder_v2_4d, embedder_name="fixture-v2-4d") as m:
        st = m.embedding_status()
        assert st["model_name"] == "fixture-v2-4d"
        assert st["indexed_current"] == 0
        assert st["pending_current"] == 1
        assert st["other_models"] == ["fixture-v1"]

        # Reindex migrates to v2-4d and drops v1 vectors
        mig = m.reindex_embeddings(drop_old_models=True)
        assert mig["indexed"] == 1
        assert mig["dropped_old_models"] == 1
        assert m.embedding_status()["other_models"] == []
        assert len(m.retrieve("gateway", mode="semantic")) == 1

        # Changing dimensions under the SAME model_name fails closed!
        m.embedder = lambda text: [1.0, 2.0]  # 2D != 4D
        with pytest.raises(ValueError, match="dimension"):
            m.retrieve("gateway", mode="semantic")

        # Invalid vectors (empty, NaN, bool) fail closed
        for bad in ([], [float("nan")], [True, False], "not-a-vector"):
            m.embedder = lambda text, b=bad: b
            with pytest.raises(ValueError):
                m.retrieve("gateway", mode="semantic")


def test_embedding_guards_missing_embedder_and_erasure_cleanup(tmp_path):
    path = tmp_path / "emb_err.db"
    with Memory(path, "A", completion=None, token_counter=len) as m:
        m.ingest("s1", "Reverse proxy", subject="host", origin="tool", observed_at=10)
        m.revise(change("s1", "Reverse proxy", text="Reverse proxy"))
        with pytest.raises(ValueError, match="embedder"):
            m.index_embeddings()
        with pytest.raises(ValueError, match="embedder"):
            m.retrieve("gateway", mode="semantic")
        with pytest.raises(ValueError, match="mode"):
            m.retrieve("gateway", mode="unknown")

        m.embedder = fixture_embedder_v1
        assert m.index_embeddings() == 1
        report = m.erase_subject("host")
        assert report["deleted_embeddings"] == 1
        assert m._db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
