"""Tests verifying the open-source developer examples run cleanly offline."""
import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _run_example(filename: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / filename)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"{filename} failed:\n{result.stderr}"
    return json.loads(result.stdout)


def test_support_agent_example_runs_end_to_end():
    report = _run_example("support_agent_memory.py")
    assert "OFFLINE" in report["mode"]
    assert report["hypothesis_before"] == "tentative"
    assert report["hypothesis_after"] == "refuted"
    assert report["verified_status"] == "verified"
    assert report["profile_stale_after_fix"] is True
    assert report["other_tenant_results"] == 0
    assert report["erased_revisions"] >= 3
    assert report["database_cleaned"] is True


def test_incident_response_playbook_example_runs_end_to_end():
    report = _run_example("incident_response_playbook.py")
    assert "OFFLINE" in report["mode"]
    assert report["initial_guess"] == "tentative"
    assert report["final_status"] == "refuted"
    assert report["history_revisions"] == 2
    assert report["other_incident_results"] == 0
    assert report["restart_processed"] == 0
    assert report["handoff_count"] <= report["handoff_budget"]
    assert report["database_cleaned"] is True


def test_sales_desk_example_runs_end_to_end():
    report = _run_example("sales_desk_memory.py")
    assert "OFFLINE" in report["mode"]
    assert report["recipient_before"] == "Jordan Lee"
    assert report["recipient_after"] == "Priya Shah"
    assert report["technical_contact"] == "Jordan Lee"
    assert report["recipient_revisions"] == 2
    assert report["other_account_results"] == 0
    assert report["database_cleaned"] is True
