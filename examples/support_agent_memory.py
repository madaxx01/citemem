"""Customer support agent memory example (offline deterministic fixtures).

Demonstrates multi-tenant namespace isolation, overturning a wrong initial
troubleshooting hypothesis with a real log, host-gated fact verification,
auto-invalidating account profiles, and GDPR subject erasure.

All callables below are deterministic offline fixtures — NOT live LLM calls.
"""
import json
from pathlib import Path
import tempfile

from citemem import Memory


TICKET = "Customer reports checkout webhook timeouts since 09:00 UTC"
DIAG_LOG = "webhook-worker error: TLS certificate expired on api-hooks.acme.example"
FIX_LOG = "TLS certificate renewed and webhook delivery restored (HTTP 200)"


def fixture_completion(request):
    """Deterministic stand-in for a structured-output LLM adapter."""
    changes = []
    for src in request["new_sources"]:
        if src["source_id"] == "ticket-101":
            changes.append({
                "key": "checkout-root-cause",
                "subject": "account:acme-prod",
                "text": "Possible payment gateway outage causing checkout webhook timeouts",
                "kind": "hypothesis",
                "status": "tentative",
                "expected_revision": 0,
                "evidence": [{"source_id": "ticket-101", "quote": TICKET}],
            })
        elif src["source_id"] == "diag-102":
            prev = next(r for r in request["current"] if r["key"] == "checkout-root-cause")
            changes.append({
                "key": "checkout-root-cause",
                "subject": "account:acme-prod",
                "text": "Not a payment gateway outage: worker logs show an expired webhook TLS certificate",
                "kind": "hypothesis",
                "status": "refuted",
                "expected_revision": prev["revision"],
                "evidence": [{"source_id": "diag-102", "quote": DIAG_LOG}],
            })
            changes.append({
                "key": "webhook-tls-issue",
                "subject": "account:acme-prod",
                "text": DIAG_LOG,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": "diag-102", "quote": DIAG_LOG}],
            })
        elif src["source_id"] == "fix-103":
            prev_fact = next(r for r in request["current"] if r["key"] == "webhook-tls-issue")
            changes.append({
                "key": "webhook-tls-issue",
                "subject": "account:acme-prod",
                "text": FIX_LOG,
                "kind": "fact",
                "status": "refuted",
                "expected_revision": prev_fact["revision"],
                "evidence": [{"source_id": "fix-103", "quote": FIX_LOG}],
            })
    return {
        "complete": True,
        "processed_ids": [s["source_id"] for s in request["new_sources"]],
        "changes": changes,
    }


def supervisor_policy(request):
    if request["verifier"] == "support-lead" and len(request["evidence"]) >= 1:
        return {"approved": True, "reason": "verified from production worker logs"}
    return {"approved": False, "reason": "requires support-lead verification"}


def fixture_summarizer(request):
    return {
        "complete": True,
        "text": "Account Summary: " + " | ".join(
            f"{r['key']}({r['status']}): {r['text']}" for r in request["records"]
        ),
        "based_on": [
            {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
            for r in request["records"]
        ],
    }


def main():
    root = Path(__file__).resolve().parents[1] / ".demo-tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="support-agent-", dir=root) as directory:
        db = Path(directory) / "support.sqlite3"
        opts = dict(
            completion=fixture_completion,
            token_counter=len,
            counter_name="fixture-character-count (NOT model tokens)",
            verification_policy=supervisor_policy,
            summarizer=fixture_summarizer,
            wal=True,
        )

        with Memory(db, "tenant:acme", **opts) as acme:
            # 1. Customer opens a ticket -> agent records a cautious tentative hypothesis
            acme.ingest("ticket-101", TICKET, subject="account:acme-prod", origin="user", observed_at=1000)
            assert acme.process_pending(max_sources=1) == 1
            hypothesis_before = acme.retrieve("gateway")[0]["status"]

            # 2. Diagnostic tool log refutes the guess and records a direct quoted fact
            acme.ingest("diag-102", DIAG_LOG, subject="account:acme-prod", origin="tool", observed_at=1020)
            assert acme.process_pending(max_sources=1, overlap=1) == 1
            hypothesis_after = acme.retrieve("gateway")[0]["status"]

            # 3. Support lead explicitly verifies the quoted fact
            verified = acme.verify(
                "account:acme-prod",
                "webhook-tls-issue",
                expected_revision=1,
                evidence=[{"source_id": "diag-102", "quote": DIAG_LOG}],
                verifier="support-lead",
                reason="confirmed on worker-03",
            )

            # 4. Build an account profile; later fix automatically marks it stale
            acme.summarize(subject="account:acme-prod")
            acme.ingest("fix-103", FIX_LOG, subject="account:acme-prod", origin="tool", observed_at=1080)
            assert acme.process_pending(max_sources=1, overlap=1) == 1
            profile = acme.artifacts(subject="account:acme-prod", include_stale=True)[0]
            ctx = acme.context("webhook", budget=2500)
            assert ctx["stale_artifacts"] == 1 and ctx["degraded"] is True

        # 5. Another tenant sharing the same SQLite file sees zero Acme records
        with Memory(db, "tenant:globex", **opts) as globex:
            other_tenant_results = len(globex.retrieve("webhook"))
            assert other_tenant_results == 0

        # 6. GDPR / offboarding hard erasure removes all Acme subject records
        with Memory(db, "tenant:acme", **opts) as acme:
            erased = acme.erase_subject("account:acme-prod")
            acme.vacuum()

        report = {
            "mode": "OFFLINE deterministic fixtures; no live model or tokenizer",
            "hypothesis_before": hypothesis_before,
            "hypothesis_after": hypothesis_after,
            "verified_status": verified["status"],
            "profile_stale_after_fix": profile["stale"],
            "other_tenant_results": other_tenant_results,
            "erased_revisions": erased["deleted_revisions"],
            "erased_artifacts": erased["deleted_artifacts"],
        }
    report["database_cleaned"] = not db.exists()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
