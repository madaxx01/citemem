# Changelog

All notable changes to `citemem` are documented in this file.

## [0.4.0] — 2026-12-13

### Added
- **Zero-dependency MCP stdio server (`citemem-mcp` / `CiteMemMCPServer`)**: pure Python stdlib JSON-RPC 2.0 Model Context Protocol server exposing 10 quote-backed memory tools (`citemem_remember`, `citemem_ingest`, `citemem_revise`, `citemem_verify`, `citemem_retrieve`, `citemem_history`, `citemem_context`, `citemem_artifacts`, `citemem_status`, `citemem_erase_subject`), `--read-only` mode, WAL concurrency, and zero-install `uvx --from citemem citemem-mcp` support for Claude Desktop, Cursor, Antigravity, and Codex. See [`docs/mcp.md`](docs/mcp.md).

## [0.3.0] — 2026-12-13

### Added
- **Auto-detected SQLite FTS5 trigram lexical prefiltering (`schema v6`)**: forward-only migration adds a trigger-synced external-content `revisions_fts` virtual table (`tokenize='trigram'`) that prefilters candidate revisions for ASCII query terms of length ≥ 3 (~32× faster on 2,000 revisions) while preserving exact arbitrary-substring parity and falling back transparently for short/non-ASCII queries or SQLite builds without FTS5. Exposed via `Memory.fts5_enabled` and `await AsyncMemory.fts5_enabled()`, with automatic FTS5 rebuild inside `vacuum()`.
- **Validation-guided completion repair helpers (`citemem.repair`)**: zero-dependency `with_repair(...)` and `with_async_repair(...)` wrappers that validate candidate responses against `citemem`'s strict provenance rules outside SQLite transactions and invoke a host repair callback with the exact `ValidationError` reason (up to `max_retries`) without weakening any epistemic invariants.
- **One-call stale-artifact refresh helpers**: `refresh_stale_artifacts(...)` and `refresh_stale_artifacts_async(...)` to rebuild all currently `stale=True` derived artifacts in a namespace or subject scope.
- **Zero-dependency Ollama adapter**: [`examples/adapters/ollama_adapter.py`](examples/adapters/ollama_adapter.py) (stdlib `urllib` only) with structured `/api/chat` output and automatic `with_repair` self-repair.
- **Contradiction & Live-Model Conformance Benchmarks (`benchmarks/`)**:
  - Offline deterministic `contradiction_benchmark.py` (`citemem` 6/6 vs. naive vector+summary 0/6).
  - Stdlib-only `live_conformance.py` testing OpenAI, Gemini, and local Ollama models (including local RTX 3060 `qwen4-35b-a3b-abliterated` at 5/5 first-pass conformance) against `completion_response_schema()`.

## [0.2.0] — 2026-12-10

### Added
- **Project renamed to `citemem`** under the **Apache License 2.0**.
- **Versioned SQLite schema migrations (`v0 → v5`)** via `PRAGMA user_version`, including `v5` secondary indexes on `sources`, `embeddings`, and `derived_artifacts`.
- **Host-gated verification policy**: `Memory(..., verification_policy=...)` and `memory.verify(...)` with persisted audit metadata (`verifications` table).
- **Derived artifacts & atomic dependency invalidation**: `summarize(...)`, `artifacts(...)`, cross-subject key collision protection, and automatic `stale=True` invalidation in the same SQLite commit as any revision, verification, or subject erasure.
- **Semantic & hybrid retrieval**: `index_embeddings(...)`, `reindex_embeddings(...)`, `embedding_status()`, ABA-safe concurrent vector writes, and `unindexed_records` degradation reporting in `context()`.
- **Operational lifecycle**: `erase_subject(...)`, `erase_namespace()`, `prune_sources(...)` (with historical provenance collision protection), `vacuum()`, plus `wal=True` and `busy_timeout_ms` SQLite options.
- **Structured, backwards-compatible exception hierarchy**: `CiteMemError`, `ConflictError`, `SnapshotConflictError`, `RevisionConflictError`, `ValidationError`, `VerificationRejectedError`, and `BudgetExceededError`.
- **Public typing & JSON Schema helpers**: PEP 561 `py.typed`, stdlib `Protocol`/`TypedDict` exports, `completion_response_schema()`, and `summary_response_schema()`.
- **Zero-dependency `AsyncMemory` wrapper**: thread-safe single-worker SQLite executor supporting both sync and `async def` callbacks.
- **Open-source examples, adapters & interactive docs**: runnable offline examples (`support_agent_memory.py`, `incident_response_playbook.py`, `sales_desk_memory.py`, `full_lifecycle_demo.py`), optional provider adapters (`examples/adapters/` for OpenAI, Anthropic, Gemini, and `tiktoken`), and archival-ledger browser playground (`site/`).

## [0.1.0]

### Added
- Initial standalone SQLite journal, bounded incremental extraction, exact verbatim-quote evidence validation, append-only revision history, optimistic concurrency checks, namespace scoping, and exact injected-counter context budgeting.
