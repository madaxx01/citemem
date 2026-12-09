"""SRE incident triage and shift-handoff playbook example (offline fixtures).

Shows how an on-call agent tracks an evolving incident:
1. Alert fires -> tentative hypothesis ("primary database saturated").
2. Telemetry probe disproves the guess ("upstream DNS resolver timeout").
3. On-call records a direct mitigation fact via explicit revise().
4. Shift handoff builds a strictly budgeted prompt context with honest flags.
5. Restarting the process replays safely with zero duplicate revisions.

All callables below are deterministic offline fixtures — NOT live LLM calls.
"""
import json
from pathlib import Path
import tempfile

from citemem import Memory


ALERT = "Alert: checkout-api p99 latency > 4.2s across us-east-1c"
TELEMETRY = "Telemetry: Postgres CPU at 14%; upstream DNS resolver timing out in us-east-1c"
MITIGATION = "Runbook applied: shifted traffic away from us-east-1c DNS pool; p99 back to 110ms"


def fixture_completion(request):
    changes = []
    for src in request["new_sources"]:
        if src["source_id"] == "alert-1":
            changes.append({
                "key": "root-cause",
                "subject": "service:checkout-api",
                "text": "Elevated p99 latency may indicate primary Postgres saturation",
                "kind": "hypothesis",
                "status": "tentative",
                "expected_revision": 0,
                "evidence": [{"source_id": "alert-1", "quote": ALERT}],
            })
        elif src["source_id"] == "telemetry-2":
            prev = next(r for r in request["current"] if r["key"] == "root-cause")
            changes.append({
                "key": "root-cause",
                "subject": "service:checkout-api",
                "text": "Postgres is healthy (14% CPU); root cause is upstream DNS timeout in us-east-1c",
                "kind": "hypothesis",
                "status": "refuted",
                "expected_revision": prev["revision"],
                "evidence": [{"source_id": "telemetry-2", "quote": TELEMETRY}],
            })
    return {
        "complete": True,
        "processed_ids": [s["source_id"] for s in request["new_sources"]],
        "changes": changes,
    }


def main():
    root = Path(__file__).resolve().parents[1] / ".demo-tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="incident-playbook-", dir=root) as directory:
        db = Path(directory) / "incidents.sqlite3"
        opts = dict(
            completion=fixture_completion,
            token_counter=len,
            counter_name="fixture-character-count (NOT model tokens)",
            wal=True,
        )

        with Memory(db, "incident:2027-0412", **opts) as inc:
            inc.ingest("alert-1", ALERT, subject="service:checkout-api", origin="tool", observed_at=2000)
            assert inc.process_pending(max_sources=1) == 1
            initial_guess = inc.retrieve("Postgres")[0]["status"]

            inc.ingest("telemetry-2", TELEMETRY, subject="service:checkout-api", origin="tool", observed_at=2030)
            assert inc.process_pending(max_sources=1, overlap=1) == 1
            # Searching the old guess ("Postgres") returns the updated refuted conclusion
            final_status = inc.retrieve("Postgres")[0]["status"]
            history = inc.history("service:checkout-api", "root-cause")

            # Host code can record a direct quoted mitigation fact via revise() without calling an LLM
            inc.ingest("mitigation-3", MITIGATION, subject="service:checkout-api", origin="user", observed_at=2090)
            inc.revise({
                "key": "mitigation-status",
                "subject": "service:checkout-api",
                "text": MITIGATION,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": "mitigation-3", "quote": MITIGATION}],
            })
            assert inc.process_pending() == 1

            handoff_budget = 2000
            handoff = inc.context("checkout-api", budget=handoff_budget)
            assert handoff["count"] == len(handoff["text"]) <= handoff_budget
            assert handoff["degraded"] is False

        # Separate incident namespace stays isolated
        with Memory(db, "incident:2027-0413", **opts) as other_inc:
            other_incident_results = len(other_inc.retrieve("checkout-api"))
            assert other_incident_results == 0

        # Crash/restart replay is idempotent
        with Memory(db, "incident:2027-0412", **opts) as restarted:
            assert restarted.ingest("alert-1", ALERT, subject="service:checkout-api", origin="tool", observed_at=2000) is False
            restart_processed = restarted.process_pending()
            assert restart_processed == 0

        report = {
            "mode": "OFFLINE deterministic fixtures; no live model or tokenizer",
            "initial_guess": initial_guess,
            "final_status": final_status,
            "history_revisions": len(history),
            "other_incident_results": other_incident_results,
            "restart_processed": restart_processed,
            "handoff_budget": handoff_budget,
            "handoff_count": handoff["count"],
            "handoff_degraded": handoff["degraded"],
        }
    report["database_cleaned"] = not db.exists()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
