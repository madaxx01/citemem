"""TDD tests for Slice 3: typed exceptions, public typing/exports, constructor validation, and WAL/busy_timeout."""
import inspect
from pathlib import Path
import tomllib
import pytest

import citemem
from citemem import Memory
from test_memory import change, response


def test_typed_exceptions_hierarchy_and_runtime_emission(tmp_path):
    from citemem import (
        CiteMemError,
        BudgetExceededError,
        ConflictError,
        RevisionConflictError,
        SnapshotConflictError,
        ValidationError,
        VerificationRejectedError,
    )

    assert issubclass(ConflictError, (CiteMemError, RuntimeError))
    assert issubclass(SnapshotConflictError, ConflictError)
    assert issubclass(RevisionConflictError, ConflictError)
    assert issubclass(ValidationError, (CiteMemError, ValueError))
    assert issubclass(VerificationRejectedError, ValidationError)
    assert issubclass(BudgetExceededError, ValidationError)

    path = tmp_path / "exc.db"
    reject_policy = lambda req: {"approved": False, "reason": "policy says no"}
    with Memory(path, "A", token_counter=len, verification_policy=reject_policy) as a, Memory(
            path, "A", token_counter=len) as b:
        a.ingest("s1", "Server: OldHTTP", subject="host", origin="tool", observed_at=10)
        a.revise(change("s1", "Server: OldHTTP", kind="fact", status="asserted", text="Server: OldHTTP"))

        # Revision conflict on revise() and verify()
        with pytest.raises(RevisionConflictError):
            a.revise(change("s1", "Server: OldHTTP", kind="fact", status="asserted",
                            text="Server: OldHTTP", expected_revision=0))
        with pytest.raises(RevisionConflictError):
            a.verify("host", "service", expected_revision=99,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP"}],
                     verifier="auditor")

        # Verification policy rejection
        with pytest.raises(VerificationRejectedError, match="policy says no"):
            a.verify("host", "service", expected_revision=1,
                     evidence=[{"source_id": "s1", "quote": "Server: OldHTTP"}],
                     verifier="auditor")

        # BudgetExceededError on process_pending max_chars, summarize max_chars, and context empty overflow
        with pytest.raises(BudgetExceededError, match="max_chars"):
            a.process_pending(max_chars=10)
        a.summarizer = lambda req: {"complete": True, "text": "x", "based_on": []}
        with pytest.raises(BudgetExceededError, match="max_chars"):
            a.summarize(subject="host", max_chars=10)

        # SnapshotConflictError on process_pending(), verify(), summarize()
        def racing_completion(req):
            b.ingest("s2", "patched", subject="host", origin="tool", observed_at=20)
            b.revise(change("s2", "patched", kind="fact", status="refuted",
                            text="patched", expected_revision=1))
            return response(req, [])

        a.completion = racing_completion
        with pytest.raises(SnapshotConflictError):
            a.process_pending()

        def racing_summarizer(req):
            b.ingest("s3", "re-check", subject="host", origin="tool", observed_at=30)
            b.revise(change("s3", "re-check", kind="fact", status="refuted",
                            text="re-check", expected_revision=2))
            return {
                "complete": True,
                "text": "summary",
                "based_on": [{"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                             for r in req["records"]],
            }

        a.summarizer = racing_summarizer
        with pytest.raises(SnapshotConflictError):
            a.summarize(subject="host")

    # BudgetExceededError when counter cannot represent empty context within budget
    with Memory(tmp_path / "empty_budget.db", "A", token_counter=lambda s: 5) as m:
        with pytest.raises(BudgetExceededError):
            m.context(budget=2)


def test_public_exports_all_protocols_py_typed_and_clean_signatures():
    assert hasattr(citemem, "__all__")
    exported = set(citemem.__all__)
    for expected in (
        "Memory",
        "SCHEMA_VERSION",
        "CiteMemError",
        "ConflictError",
        "SnapshotConflictError",
        "RevisionConflictError",
        "ValidationError",
        "VerificationRejectedError",
        "BudgetExceededError",
        "CompletionFn",
        "TokenCounterFn",
        "VerificationPolicyFn",
        "SummarizerFn",
        "EmbedderFn",
    ):
        assert expected in exported
        assert hasattr(citemem, expected)

    # No leaked stdlib modules in __all__ or top-level namespace
    for leaked in ("sqlite3", "json", "copy", "math"):
        assert leaked not in exported
        assert not hasattr(citemem, leaked)

    # retrieve() public signature must not leak internal _query_vector parameter
    assert "_query_vector" not in inspect.signature(Memory.retrieve).parameters

    # completion defaults to None
    assert inspect.signature(Memory.__init__).parameters["completion"].default is None

    # PEP 561 py.typed marker present
    pkg_dir = Path(citemem.__file__).resolve().parent
    assert (pkg_dir / "py.typed").is_file()


def test_package_version_attribute_matches_pyproject():
    assert "__version__" in citemem.__all__
    assert isinstance(citemem.__version__, str) and citemem.__version__
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    assert citemem.__version__ == pyproject["project"]["version"]


def test_constructor_validation_and_sqlite_concurrency_options(tmp_path):
    path = tmp_path / "opts.db"

    for bad_name in ("", "   ", 123, None):
        with pytest.raises(ValueError, match="counter_name"):
            Memory(path, "A", token_counter=len, counter_name=bad_name)

    for bad_counter in (None, "len", 42):
        with pytest.raises(ValueError, match="token_counter"):
            Memory(path, "A", token_counter=bad_counter)

    for bad_timeout in (-1, True, 1.5, "5000"):
        with pytest.raises(ValueError, match="busy_timeout_ms"):
            Memory(path, "A", token_counter=len, busy_timeout_ms=bad_timeout)

    for bad_wal in ("true", 1, None):
        with pytest.raises(ValueError, match="wal"):
            Memory(path, "A", token_counter=len, wal=bad_wal)

    # Default completion=None works, and wal=True + busy_timeout_ms configure SQLite pragmas
    with Memory(path, "A", token_counter=len, wal=True, busy_timeout_ms=2500) as m:
        assert m.completion is None
        assert m._db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert m._db.execute("PRAGMA busy_timeout").fetchone()[0] == 2500

    # wal=True with :memory: succeeds cleanly
    with Memory(":memory:", "A", token_counter=len, wal=True) as mem:
        assert mem.schema_version == citemem.SCHEMA_VERSION
