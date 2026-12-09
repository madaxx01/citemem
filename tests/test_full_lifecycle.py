"""End-to-end integration test for all 4 new capabilities + runnable demo script."""
import json
from pathlib import Path
import subprocess
import sys


def test_full_lifecycle_demo_runs_as_script():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root / "examples" / "full_lifecycle_demo.py")],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    from citemem import SCHEMA_VERSION
    assert report["upgraded_schema_version"] == SCHEMA_VERSION
    assert report["verified_status"] == "verified"
    assert report["verified_by"] == "security-lead"
    assert report["profile_version"] == 1
    assert report["semantic_hits_before_refute"] == 1
    assert report["fresh_context_artifacts"] == 1
    assert report["stale_artifacts_after_refute"] == 1
    assert report["degraded_after_invalidation"] is True
    assert report["pruned_noise_sources"] == 1
    assert report["migrated_embeddings"] == 1
    assert report["dropped_old_model_embeddings"] == 1
    assert report["hybrid_hits_after_migration"] == 1
    assert report["erased_revisions"] == 3
    assert report["erased_verifications"] == 1
    assert report["erased_artifacts"] == 1
    assert report["erased_embeddings"] == 1
    assert report["database_cleaned"] is True
