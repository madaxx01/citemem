"""TDD regression tests for all 5 findings from Astra's review."""
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import pytest

from citemem import Memory, ValidationError
from test_embeddings import fixture_embedder_v1
from test_memory import change, response


def _summarizer(req):
    return {
        "complete": True,
        "text": "SUMMARY: " + "; ".join(f"{r['subject']}={r['text']}" for r in req["records"]),
        "based_on": [
            {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
            for r in req["records"]
        ],
    }


def test_embedding_write_rejected_after_erase_and_recreate_aba_race(tmp_path):
    """P1: erase_subject/erase_namespace + recreate at rev=1 must not inherit old record's vector."""
    path = tmp_path / "aba_emb.db"
    with Memory(path, "A", token_counter=len, embedder=fixture_embedder_v1, embedder_name="v1") as a, Memory(
            path, "A", token_counter=len, embedder=fixture_embedder_v1, embedder_name="v1") as b:
        a.ingest("s1", "Reverse proxy exposed", subject="host", origin="tool", observed_at=10)
        a.revise(change("s1", "Reverse proxy exposed", text="Reverse proxy exposed"))

        def aba_erase_subject(text):
            b.erase_subject("host")
            b.ingest("s2", "Postgres database exposed", subject="host", origin="tool", observed_at=20)
            b.revise(change("s2", "Postgres database exposed", text="Postgres database exposed", expected_revision=0))
            return fixture_embedder_v1(text)

        a.embedder = aba_erase_subject
        assert a.index_embeddings() == 0
        assert a._db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
        assert a.embedding_status()["pending_current"] == 1

        # Same ABA race via erase_namespace() during reindex_embeddings()
        def aba_erase_namespace(text):
            b.erase_namespace()
            b.ingest("s3", "OpenSSH port22 exposed", subject="host", origin="tool", observed_at=30)
            b.revise(change("s3", "OpenSSH port22 exposed", text="OpenSSH port22 exposed", expected_revision=0))
            return fixture_embedder_v1(text)

        a.embedder = aba_erase_namespace
        report = a.reindex_embeddings()
        assert report["indexed"] == 0
        assert a._db.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
        assert a.embedding_status()["pending_current"] == 1

        # Clean indexing afterwards embeds the real replacement record (OpenSSH), not proxy/Postgres
        a.embedder = fixture_embedder_v1
        assert a.index_embeddings() == 1
        assert a.embedding_status()["pending_current"] == 0
        assert a.retrieve("ssh", mode="semantic")[0]["text"] == "OpenSSH port22 exposed"
        assert a.retrieve("sql", mode="semantic") == []


def test_summarize_rejects_cross_subject_artifact_key_collision(tmp_path):
    """P2: summarize() must not allow one subject's profile or summary to overwrite another scope's key."""
    path = tmp_path / "art_collision.db"
    with Memory(path, "A", token_counter=len, summarizer=_summarizer) as m:
        m.ingest("s1", "OldHTTP on host-1", subject="host-1", origin="tool", observed_at=10)
        m.revise(change("s1", "OldHTTP on host-1", subject="host-1", text="OldHTTP on host-1"))
        m.ingest("s2", "Nginx on host-2", subject="host-2", origin="tool", observed_at=12)
        m.revise(change("s2", "Nginx on host-2", subject="host-2", text="Nginx on host-2"))

        p1 = m.summarize(subject="host-1", key="shared-profile")
        assert p1["subject"] == "host-1" and p1["version"] == 1

        # Different subject reusing same artifact_key must fail closed
        with pytest.raises(ValidationError, match="subject|collision|belongs"):
            m.summarize(subject="host-2", key="shared-profile")

        # Original host-1 profile must remain untouched
        arts_h1 = m.artifacts(subject="host-1")
        assert len(arts_h1) == 1
        assert arts_h1[0]["version"] == 1
        assert "host-1" in arts_h1[0]["text"]

        # Same subject updating its own artifact_key still succeeds and bumps version
        p1_v2 = m.summarize(subject="host-1", key="shared-profile")
        assert p1_v2["version"] == 2 and p1_v2["subject"] == "host-1"

        # Namespace-wide summary (subject=None) vs subject-scoped summary sharing key must fail closed
        m.summarize(subject=None, key="shared-summary", kind="summary")
        with pytest.raises(ValidationError, match="subject|collision|belongs"):
            m.summarize(subject="host-1", key="shared-summary", kind="summary")


def test_context_reports_incomplete_semantic_index_coverage(tmp_path):
    """P2: context() must report unindexed_records and degraded=True when semantic/hybrid index is incomplete."""
    path = tmp_path / "ctx_unindexed.db"
    with Memory(path, "A", completion=lambda req: response(req, []), token_counter=len,
                embedder=fixture_embedder_v1, embedder_name="v1") as m:
        m.ingest("s1", "Reverse proxy patched", subject="host-web", origin="tool", observed_at=10)
        m.revise(change("s1", "Reverse proxy patched", subject="host-web", key="web",
                        text="Reverse proxy patched"))
        m.ingest("s2", "Postgres database exposed", subject="host-db", origin="tool", observed_at=20)
        m.revise(change("s2", "Postgres database exposed", subject="host-db", key="db",
                        text="Postgres database exposed"))
        m.process_pending()

        # Index only 1 of 2 current records
        assert m.index_embeddings(max_records=1) == 1
        assert m.embedding_status()["pending_current"] == 1

        # Lexical mode is unaffected by embedding coverage
        ctx_lex = m.context("Reverse", budget=5000, mode="lexical")
        assert ctx_lex["unindexed_records"] == 0
        assert ctx_lex["degraded"] is False

        # Semantic mode reports incomplete index coverage and marks degraded=True
        ctx_sem = m.context("sql", budget=5000, mode="semantic")
        assert ctx_sem["unindexed_records"] == 1
        assert ctx_sem["degraded"] is True

        # Hybrid mode with semantic_weight > 0 reports incomplete index coverage
        ctx_hyb = m.context("sql", budget=5000, mode="hybrid", semantic_weight=0.5)
        assert ctx_hyb["unindexed_records"] == 1
        assert ctx_hyb["degraded"] is True

        # Hybrid mode with semantic_weight == 0.0 does not rely on embeddings
        ctx_hyb0 = m.context("Reverse", budget=5000, mode="hybrid", semantic_weight=0.0)
        assert ctx_hyb0["unindexed_records"] == 0
        assert ctx_hyb0["degraded"] is False

        # Budget 0 (metadata_omitted) still exposes unindexed_records
        ctx_zero = m.context("sql", budget=0, mode="semantic")
        assert ctx_zero["metadata_omitted"] is True
        assert ctx_zero["unindexed_records"] == 1

        # After indexing remaining record, semantic context is no longer degraded
        assert m.index_embeddings() == 1
        ctx_sem_done = m.context("sql", budget=5000, mode="semantic")
        assert ctx_sem_done["unindexed_records"] == 0
        assert ctx_sem_done["degraded"] is False


def test_validation_error_raised_consistently_across_all_modules(tmp_path):
    """P2: all contract/input/schema validation errors must raise public ValidationError."""
    # schema.py: future schema version
    future_db = tmp_path / "future.db"
    with sqlite3.connect(future_db) as conn:
        conn.execute("PRAGMA user_version = 999")
    with pytest.raises(ValidationError, match="schema version"):
        Memory(future_db, "A", token_counter=len)

    path = tmp_path / "val_consistency.db"
    approve = lambda req: {"approved": True, "reason": "ok"}
    with Memory(path, "A", token_counter=len, verification_policy=approve,
                summarizer=_summarizer, embedder=fixture_embedder_v1, embedder_name="v1") as m:
        m.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)

        # validation.py via process_pending() and revise()
        m.completion = lambda req: {"bad": True}
        with pytest.raises(ValidationError):
            m.process_pending()
        with pytest.raises(ValidationError):
            m.revise(change("s1", "nonexistent quote"))

        # Seed asserted fact for verification/artifacts/embeddings checks
        m.revise(change("s1", "Server: OldHTTP", kind="fact", status="asserted", text="Server: OldHTTP"))

        # verification.py evidence validation
        with pytest.raises(ValidationError):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "missing", "quote": "Server: OldHTTP"}],
                     verifier="auditor")
        with pytest.raises(ValidationError):
            m.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "wrong quote"}],
                     verifier="auditor")

        # artifacts.py params & response validation
        with pytest.raises(ValidationError):
            m.summarize(subject="host", max_records=0)
        m.summarizer = lambda req: {"complete": True, "text": "x", "based_on": []}
        with pytest.raises(ValidationError):
            m.summarize(subject="host")

        # embeddings.py retrieval options, vector validation, dimension mismatch
        with pytest.raises(ValidationError):
            m.retrieve("OldHTTP", mode="invalid")
        with pytest.raises(ValidationError):
            m.retrieve("OldHTTP", mode="hybrid", semantic_weight=2.0)
        assert m.index_embeddings() == 1
        m.embedder = lambda text: []
        with pytest.raises(ValidationError):
            m.retrieve("OldHTTP", mode="semantic")
        m.embedder = lambda text: [1.0, 2.0]  # 2D != 3D stored
        with pytest.raises(ValidationError, match="dimension"):
            m.retrieve("OldHTTP", mode="semantic")


def test_browser_simulator_and_python_lexical_search_parity(tmp_path):
    """Browser site/engine.js lexical search must match Python Memory.retrieve() on shared fixtures."""
    root = Path(__file__).resolve().parents[1]
    fixture = json.loads((root / "tests" / "fixtures" / "lexical_parity_cases.json").read_text(encoding="utf-8"))

    # 1. Run fixture against Python Memory
    py_results = {}
    with Memory(tmp_path / "parity.db", "assessment-A", token_counter=len) as m:
        for src in fixture["sources"]:
            m.ingest(
                src["source_id"],
                src["text"],
                subject=src["subject"],
                origin=src["origin"],
                observed_at=src["observed_at"],
            )
        for batch in fixture["batches"]:
            m.completion = lambda req, b=batch: {
                "complete": True,
                "processed_ids": b["processed_ids"],
                "changes": b["changes"],
            }
            assert m.process_pending(max_sources=len(batch["processed_ids"])) == len(batch["processed_ids"])

        for case in fixture["queries"]:
            hits = [[r["subject"], r["key"]] for r in m.retrieve(case["query"])]
            assert hits == case["expected"], f"Python mismatch for query={case['query']!r}"
            py_results[case["query"]] = hits

    # 2. Run exact same fixture against site/engine.js via Node.js
    node_bin = shutil.which("node")
    if node_bin is None:
        pytest.skip("node not available for browser engine parity check")

    js_runner = r"""
    const fs = require("fs");
    const vm = require("vm");
    const [enginePath, fixturePath] = process.argv.slice(1);
    const code = fs.readFileSync(enginePath, "utf8");
    const fixture = JSON.parse(fs.readFileSync(fixturePath, "utf8"));
    const sandbox = { window: {}, console };
    vm.runInNewContext(code, sandbox);
    const sim = new sandbox.window.CiteMemSite.MemorySim();
    for (const src of fixture.sources) {
      sim.ingest("assessment-A", src);
    }
    for (const batch of fixture.batches) {
      sim.applyExtraction("assessment-A", batch);
    }
    const out = {};
    for (const q of fixture.queries) {
      out[q.query] = sim.retrieve("assessment-A", q.query).map((r) => [r.subject, r.key]);
    }
    process.stdout.write(JSON.stringify(out));
    """
    proc = subprocess.run(
        [node_bin, "-e", js_runner, str(root / "site" / "engine.js"),
         str(root / "tests" / "fixtures" / "lexical_parity_cases.json")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    js_results = json.loads(proc.stdout)
    assert js_results == py_results
