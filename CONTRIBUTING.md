# Contributing to citemem

Contributions are welcome! `citemem` aims to stay small, zero-dependency, well-tested, and strict about evidence and isolation invariants.

## Development Setup

Requirements: Python >= 3.11 (and Node.js >= 20 if you edit `site/`).

```bash
# Using uv
uv sync
uv run pytest -q

# Or using standard venv + pip
python -m venv .venv
.venv/bin/pip install -e . pytest
.venv/bin/pytest -q
```

## Core Engineering Principles

1. **Zero runtime dependencies:** `src/citemem/` uses only Python >= 3.11 and the standard library (`sqlite3`, `json`, `asyncio`, `typing`, etc.). Optional provider integrations belong in `examples/adapters/`.
2. **No implicit side effects:** Never create HTTP clients, background threads, model calls, or environment-variable discovery at import time.
3. **Short SQLite transactions outside model calls:** Any injected callable (`completion`, `verification_policy`, `summarizer`, `embedder`) must run outside SQLite transactions and commit under optimistic `(checkpoint, generation)` or `expected_revision` checks.
4. **Never weaken invariants to make tests pass:** Namespace scoping, exact verbatim quote checks, timestamp monotonicity, and fail-closed validation are core safety guarantees.
5. **Test-driven changes:** Add real SQLite integration tests reproducing any bug or covering any new behavior before implementing the fix. Stub only the model/provider boundary.

## Running Verification Checks

```bash
# Full test suite (includes real SQLite tests, examples, and site/engine.js parity)
pytest -q

# Runnable offline examples
python examples/support_agent_memory.py
python examples/incident_response_playbook.py
python examples/sales_desk_memory.py
python examples/full_lifecycle_demo.py

# Browser site syntax check (requires Node.js)
node --check site/app.js
node --check site/sales.js
```

## License

By submitting a contribution, you agree that your contribution is licensed under the [Apache License, Version 2.0](LICENSE).
