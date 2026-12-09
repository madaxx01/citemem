"""Sales account desk example — Python companion to site/index.html.

Runs the exact Acme Studio proposal-routing scenario from the interactive
browser demo using real SQLite persistence, quote-backed revisions, strict
per-account namespace isolation, and budgeted briefing context.

All callables below are deterministic offline fixtures — NOT live LLM calls.
"""
import json
from pathlib import Path
import tempfile

from citemem import Memory


DISCOVERY_CALL = (
    "Proposal recipient: Jordan Lee. "
    "Our commitment: pricing for 25 seats by Friday. "
    "Technical contact: Jordan Lee."
)
EMAIL_UPDATE = (
    "Priya Shah is handling purchasing now. Please send her the proposal. "
    "I'll still be your technical contact. Thanks, Jordan Lee."
)


def fixture_completion(request):
    changes = []
    for src in request["new_sources"]:
        if src["source_id"] == "proposal-0":
            changes.extend([
                {
                    "key": "recipient",
                    "subject": "Acme Studio",
                    "text": "Jordan Lee",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "proposal-0", "quote": "Jordan Lee"}],
                },
                {
                    "key": "terms",
                    "subject": "Acme Studio",
                    "text": "pricing for 25 seats by Friday",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "proposal-0", "quote": "pricing for 25 seats by Friday"}],
                },
                {
                    "key": "technical",
                    "subject": "Acme Studio",
                    "text": "Jordan Lee",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "proposal-0", "quote": "Jordan Lee"}],
                },
            ])
        elif src["source_id"] == "proposal-1":
            prev = next(r for r in request["current"] if r["key"] == "recipient")
            changes.append({
                "key": "recipient",
                "subject": "Acme Studio",
                "text": "Priya Shah",
                "kind": "fact",
                "status": "asserted",
                "expected_revision": prev["revision"],
                "evidence": [{"source_id": "proposal-1", "quote": "Priya Shah"}],
            })
    return {
        "complete": True,
        "processed_ids": [s["source_id"] for s in request["new_sources"]],
        "changes": changes,
    }


def main():
    root = Path(__file__).resolve().parents[1] / ".demo-tmp"
    root.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sales-desk-", dir=root) as directory:
        db = Path(directory) / "sales.sqlite3"
        opts = dict(
            completion=fixture_completion,
            token_counter=len,
            counter_name="fixture-character-count (NOT model tokens)",
        )

        with Memory(db, "account:acme-studio", **opts) as acme:
            acme.ingest("proposal-0", DISCOVERY_CALL, subject="Acme Studio", origin="user", observed_at=1798761600)
            assert acme.process_pending(max_sources=1) == 1
            recipient_before = next(r["text"] for r in acme.retrieve() if r["key"] == "recipient")

            acme.ingest("proposal-1", EMAIL_UPDATE, subject="Acme Studio", origin="user", observed_at=1798848000)
            assert acme.process_pending(max_sources=1, overlap=1) == 1

            current = {r["key"]: r["text"] for r in acme.retrieve()}
            recipient_history = acme.history("Acme Studio", "recipient")
            brief = acme.context("Acme Studio", budget=2500)
            assert brief["count"] == len(brief["text"]) <= 2500
            assert brief["degraded"] is False

        with Memory(db, "account:juniper-goods", **opts) as juniper:
            other_account_results = len(juniper.retrieve("Acme Studio"))
            assert other_account_results == 0

        report = {
            "mode": "OFFLINE deterministic fixtures; no live model or tokenizer",
            "recipient_before": recipient_before,
            "recipient_after": current["recipient"],
            "technical_contact": current["technical"],
            "terms": current["terms"],
            "recipient_revisions": len(recipient_history),
            "other_account_results": other_account_results,
            "brief_count": brief["count"],
        }
    report["database_cleaned"] = not db.exists()
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
