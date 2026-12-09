"""Offline full-lifecycle demo exercising migrations, verification, artifacts, embeddings, and erasure.

All completion, verification-policy, summarization, embedding, and token-counting
callables are deterministic offline fixtures — NOT live model calls or real tokenizers.
"""
import json
from pathlib import Path
import sqlite3
import tempfile

from citemem import Memory


BANNER = "Server: OldHTTP/1.0"
CONFIRM = "Secondary scanner confirms Server: OldHTTP/1.0 on edge reverse proxy"
PATCHED = "Protocol probe: patched gateway; OldHTTP/1.0 no longer served"
NOISE = "Routine healthcheck OK"

CONCEPTS = {
    "proxy": (1.0, 0.0, 0.0),
    "gateway": (0.95, 0.0, 0.0),
    "oldhttp": (0.9, 0.2, 0.0),
    "patched": (0.8, 0.5, 0.0),
    "ssh": (0.0, 1.0, 0.0),
    "database": (0.0, 0.0, 1.0),
}


def fixture_completion(request):
    changes = []
    for src in request["new_sources"]:
        if src["source_id"] == "banner":
            changes.append(dict(
                key="service-banner", subject="host:edge-01",
                text=BANNER, kind="fact", status="asserted", expected_revision=0,
                evidence=[dict(source_id="banner", quote=BANNER)],
            ))
        elif src["source_id"] == "patched":
            prev = next(r for r in request["current"] if r["key"] == "service-banner")
            changes.append(dict(
                key="service-banner", subject="host:edge-01",
                text=PATCHED, kind="fact", status="refuted",
                expected_revision=prev["revision"],
                evidence=[dict(source_id="patched", quote=PATCHED)],
            ))
    return dict(
        complete=True,
        processed_ids=[s["source_id"] for s in request["new_sources"]],
        changes=changes,
    )


def fixture_verification_policy(request):
    if len(request["evidence"]) >= 1 and request["verifier"] == "security-lead":
        return {"approved": True, "reason": "independent scanner corroborated asserted banner"}
    return {"approved": False, "reason": "requires security-lead verifier"}


def fixture_summarizer(request):
    deps = [
        {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
        for r in request["records"]
    ]
    lines = [f"{r['key']}({r['status']}): {r['text']}" for r in request["records"]]
    return {
        "complete": True,
        "text": f"Profile[{request['artifact_key']}]: " + " | ".join(lines),
        "based_on": deps,
    }


def fixture_embedder_v1(text):
    tokens = text.casefold().replace(":", " ").replace("/", " ").replace("-", " ").split()
    vec = [0.0, 0.0, 0.0]
    for tok in tokens:
        if tok in CONCEPTS:
            c = CONCEPTS[tok]
            vec[0] += c[0]
            vec[1] += c[1]
            vec[2] += c[2]
    return vec


def fixture_embedder_v2(text):
    base = fixture_embedder_v1(text)
    return [base[0], base[1], base[2], 0.5 if any(base) else 0.0]


def _seed_legacy_v0_schema(path):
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
        PRAGMA user_version = 0;
    """)
    conn.commit()
    conn.close()


def main():
    root = Path(__file__).resolve().parents[1] / ".demo-tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="full-lifecycle-", dir=root) as directory:
        db = Path(directory) / "memory.sqlite3"
        _seed_legacy_v0_schema(db)

        options = dict(
            completion=fixture_completion,
            token_counter=len,
            counter_name="fixture-character-count (NOT model tokens)",
            verification_policy=fixture_verification_policy,
            summarizer=fixture_summarizer,
            embedder=fixture_embedder_v1,
            embedder_name="fixture-concepts-v1",
        )
        with Memory(db, "assessment-A", **options) as m:
            upgraded_schema = m.schema_version
            m.ingest("noise", NOISE, subject="host:edge-01", origin="tool", observed_at=900)
            m.ingest("banner", BANNER, subject="host:edge-01", origin="tool", observed_at=1000)
            m.ingest("confirm", CONFIRM, subject="host:edge-01", origin="tool", observed_at=1005)
            assert m.process_pending() == 3

            verified = m.verify(
                "host:edge-01", "service-banner",
                expected_revision=1,
                evidence=[dict(source_id="confirm", quote=BANNER)],
                verifier="security-lead",
                reason="corroborated by secondary scanner",
            )
            profile = m.summarize(subject="host:edge-01")
            assert m.index_embeddings() == 1
            sem_hits = m.retrieve("gateway", mode="semantic")
            ctx_fresh = m.context("gateway", budget=4000, mode="semantic")

            # Refute verified fact -> automatically invalidates profile
            m.ingest("patched", PATCHED, subject="host:edge-01", origin="tool", observed_at=1020)
            assert m.process_pending() == 1
            stale_artifacts = [a for a in m.artifacts(include_stale=True) if a["stale"]]
            ctx_after_refute = m.context("OldHTTP", budget=4000)

            # Prune unreferenced consumed noise older than 950 (keeps referenced banner/confirm/patched)
            prune_report = m.prune_sources(before_observed_at=950)

        # Reopen with v2 embedder and migrate vectors
        options_v2 = dict(options, embedder=fixture_embedder_v2, embedder_name="fixture-concepts-v2-4d")
        with Memory(db, "assessment-A", **options_v2) as m2:
            mig_report = m2.reindex_embeddings(drop_old_models=True)
            hyb_hits = m2.retrieve("OldHTTP", mode="hybrid")
            erase_report = m2.erase_subject("host:edge-01")
            m2.vacuum()

        report = dict(
            mode="OFFLINE deterministic fixtures; no live model or tokenizer",
            upgraded_schema_version=upgraded_schema,
            verified_status=verified["status"],
            verified_by=verified["verification"]["verifier"],
            profile_version=profile["version"],
            semantic_hits_before_refute=len(sem_hits),
            fresh_context_artifacts=len(ctx_fresh["derived_artifacts"]),
            stale_artifacts_after_refute=len(stale_artifacts),
            degraded_after_invalidation=ctx_after_refute["degraded"],
            pruned_noise_sources=prune_report["deleted_sources"],
            migrated_embeddings=mig_report["indexed"],
            dropped_old_model_embeddings=mig_report["dropped_old_models"],
            hybrid_hits_after_migration=len(hyb_hits),
            erased_revisions=erase_report["deleted_revisions"],
            erased_verifications=erase_report["deleted_verifications"],
            erased_artifacts=erase_report["deleted_artifacts"],
            erased_embeddings=erase_report["deleted_embeddings"],
        )
    report["database_cleaned"] = not db.exists()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
