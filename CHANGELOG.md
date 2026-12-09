# Changelog

All notable changes to `citemem` are documented in this file.

## [0.2.0] — Unreleased / Public Preview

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
