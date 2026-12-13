"""Offline CI verification tests for citemem benchmarks."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _run_benchmark(script: str, *extra_args: str) -> dict:
    result = subprocess.run(
        [sys.executable, str(ROOT / "benchmarks" / script), "--json", *extra_args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"{script} failed:\n{result.stderr}"
    return json.loads(result.stdout)


def test_contradiction_benchmark_citemem_passes_all_scenarios():
    report = _run_benchmark("contradiction_benchmark.py")
    assert report["suite"] == "citemem-contradiction-benchmark"
    assert report["total_scenarios"] == 6
    assert report["citemem_passed"] == 6
    assert report["naive_passed"] == 0
    for scenario in report["scenarios"]:
        assert scenario["citemem_passed"] is True, scenario


def test_live_conformance_offline_verifies_first_pass_and_single_retry_repair():
    report = _run_benchmark("live_conformance.py", "--provider", "offline")
    assert report["suite"] == "citemem-live-conformance"
    assert report["total_cases"] == 5
    assert report["passed_first_try"] == 4
    assert report["repaired_count"] == 1
    assert report["passed_with_repair"] == 5
    for case in report["cases"]:
        assert case["passed"] is True, case
