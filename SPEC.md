# citemem Technical Specification

This document specifies the storage, epistemic, transactional, and budgeting guarantees of `citemem` v0.4.0.

## 1. Core API & Scoping Contract

Every `Memory(path, namespace, ...)` connection is permanently scoped to a single `namespace`. All journal writes, retrievals, history lookups, evidence resolution, verifications, derived artifacts, embeddings, pruning, and erasures filter strictly by `namespace` with no global fallback.

Use one `Memory` connection per thread (prefer `with Memory(...) as memory:`), or use `AsyncMemory` for `asyncio` applications.

- `ingest(source_id, text, *, subject, origin, observed_at) -> bool`: immutable source IDs within a namespace. Identical replay returns `False`; different content or metadata with the same ID (or colliding with pruned historical revision provenance) raises `ValidationError`. `origin` must be `user`, `tool`, `agent`, or `persona`; `observed_at` must be finite UTC Unix seconds losslessly representable as SQLite `REAL` (binary64).
- `process_pending(*, max_sources=32, overlap=4, max_current=32, max_chars=64000) -> int`: consumes a bounded batch of pending sources and returns the count consumed (0 without calling `completion` when caught up).
- `revise(change) -> MemoryRecord`: evidence-backed explicit revision using `expected_revision` (`0` for a new `(subject, key)`). Does not advance `checkpoint`. Consumed sources remain eligible for ordinary historical corrections; reopening `refuted -> tentative` requires a cited unconsumed `user`/`tool` observation resolved under the write lock.
- `verify(subject, key, *, expected_revision, evidence, verifier, reason="", verified_at=None) -> MemoryRecord`: promotes an `asserted` `fact` to `verified` only if the host-injected `verification_policy` returns `{"approved": True, "reason": "..."}` outside the write transaction. Audit metadata is persisted in `verifications` and returned under `record["verification"]`.
- `retrieve(query="", *, mode="lexical", semantic_weight=0.5, min_score=None) -> list[MemoryRecord]`: returns only current conclusions (never superseded versions). Lexical mode performs case-insensitive whitespace-AND substring search across `subject`, `key`, and `text` of both current and historical revisions, returning only the current revision.
- `history(subject, key) -> list[MemoryRecord]`: ordered append-only revisions with original provenance, verification metadata, and `superseded` flags.
- `context(query="", *, budget=2000, include_artifacts=True, mode="lexical", semantic_weight=0.5, min_score=None) -> ContextResult`: returns `text`, exact injected-counter `count`, `counter`, `omitted`, `omitted_artifacts`, `stale_artifacts`, `unindexed_records`, `degraded`, `metadata_omitted`, `pending`, `checkpoint`, `latest_source_observed_at`, `latest_consumed_source_observed_at`, and `derived_artifacts`.

## 2. Completion Boundary: Strict Dictionary Contract

`process_pending()` passes a detached deep copy of this dictionary to `completion(request)` outside any SQLite transaction:

- `namespace`: current namespace
- `new_sources`: ordered, bounded, unconsumed source records
- `overlap`: bounded prior journal records (**context only**)
- `overlap_context_only`: `True`
- `current`: bounded current records for subjects appearing in `new_sources`
- `current_omitted`: count of matching current records excluded by `max_current`

`len(json.dumps(request, ensure_ascii=False))` must fit `max_chars` before inference; oversized batches raise `BudgetExceededError` without truncating evidence or advancing `checkpoint`.

`completion(request)` must return a dictionary conforming to `citemem.completion_response_schema()`:

```python
{
    "complete": True,
    "processed_ids": ["ticket-101"],  # every NEW source_id, once, in order
    "changes": [{
        "key": "checkout-root-cause",
        "subject": "account:acme",
        "text": "Possible payment gateway outage causing webhook timeouts",
        "kind": "hypothesis",
        "status": "tentative",
        "expected_revision": 0,
        "evidence": [{"source_id": "ticket-101", "quote": "checkout webhook timeouts"}],
    }],
}
```

### Epistemic & Provenance Rules

- No extra or missing fields, no duplicate `(subject, key)` identities in `changes`, and no duplicate `(source_id, quote)` entries in `evidence`.
- Every cited evidence item must come from the namespace snapshot, match the change's `subject`, and contain a nonempty verbatim substring `quote` present in that source's `text`. At least one cited source must be in `new_sources` (overlap alone cannot authorize a change).
- **`hypothesis`** (`tentative` or `refuted`; never `verified`): initial tentative inference may cite any origin. Refutation requires `user`/`tool` evidence. Reopening `refuted -> tentative` requires a cited unconsumed `user`/`tool` observation.
- **`fact`** (`asserted` or `refuted`; `verified` only via `verify()`): requires `user`/`tool` evidence. An `asserted` fact's `text` must **exact-match** a supporting quote (from a new source during extraction mutations).
- A key's `kind` is permanent (`hypothesis` cannot morph into `fact`). A `verified` fact cannot be downgraded to `asserted`, but can be `refuted` by strictly newer `user`/`tool` evidence.
- **Temporal monotonicity:** Mutations normally require every cited source's `observed_at` to be strictly greater than the current record's `observed_at`. **Exception for hypothesis refutations:** every cited source must be strictly newer than the maximum `user`/`tool` observation time across that identity's prior revisions, so later agent speculation cannot block a valid observational refutation.
- **Exact-current extraction acknowledgement:** If an explicit `revise()` already applied a pending source before `process_pending()` runs, extraction may acknowledge the exact current revision (`text`, `kind`, `status`, and ordered `evidence` identical, `expected_revision` equal to `revision` or `revision - 1`) without creating duplicate history.

## 3. Transactions, Concurrency & Exceptions

```text
journal -> bounded read snapshot -> completion outside tx -> validate
-> BEGIN IMMEDIATE -> compare (checkpoint, generation) -> append revisions
-> invalidate dependent artifacts -> advance checkpoint -> COMMIT
```

- All injected callables (`completion`, `verification_policy`, `summarizer`, `embedder`) run strictly outside SQLite transactions.
- Structured exceptions inherit from built-in types for backwards compatibility:
  - `CiteMemError(Exception)`
  - `ConflictError(CiteMemError, RuntimeError)` → `SnapshotConflictError`, `RevisionConflictError`
  - `ValidationError(CiteMemError, ValueError)` → `VerificationRejectedError`, `BudgetExceededError`
- Pass `wal=True` and `busy_timeout_ms=5000` for concurrent multi-connection workloads, or use `AsyncMemory` for `asyncio` apps (dedicated single-thread SQLite executor with async callback bridging).

## 4. Context Budgets & Derived Artifacts

- `context()` measures every full rendered candidate (metadata JSON + records + optional fresh derived artifacts) with the injected `token_counter` without assuming tokenizer additivity or monotonicity.
- Authoritative current records are packed before derived artifacts. If even the metadata header cannot fit `budget`, `context()` returns `text=""`, `metadata_omitted=True`, and `degraded=True`.
- `degraded=True` is set whenever any of `pending`, `omitted`, `omitted_artifacts`, query-relevant `stale_artifacts`, or `unindexed_records` (in semantic / weighted hybrid mode) is nonzero.
- `summarize(...)` builds bounded `subject_profile` or namespace `summary` artifacts with exact `based_on` `(subject, key, revision)` dependencies and rejects cross-subject key collisions. Any subsequent revision, verification, or subject erasure atomically flips dependent artifacts to `stale=True` in the same transaction.

## 5. Schema Migrations, Embeddings & Operational Lifecycle

- **Migrations (`schema.py`):** Forward-only transactional `PRAGMA user_version` upgrades (`v0 → v6`), including `v5` secondary indexes on `sources`, `embeddings`, and `derived_artifacts`, and `v6` auto-detected trigger-synced SQLite FTS5 `trigram` lexical prefiltering (`revisions_fts`, exposed via `fts5_enabled`, rebuilt automatically after `vacuum()`, with transparent full-scan fallback for terms `< 3` chars, non-ASCII queries, or builds without FTS5). Unsupported future schema versions fail closed with `ValidationError`.
- **Embeddings (`embeddings.py`):** `index_embeddings()` and `reindex_embeddings(drop_old_models=True)` compute vectors outside transactions, enforce consistent vector dimensions per `(namespace, model_name)`, and verify the current `MAX(revision)` row's full payload inside `BEGIN IMMEDIATE` to prevent stale or ABA erase-and-recreate writes.
- **Lifecycle:** `erase_subject(subject)` and `erase_namespace()` atomically delete scoped data across all tables and bump `generation`; `prune_sources(before_observed_at=..., keep_referenced=True)` deletes only consumed sources older than the cutoff; `vacuum()` compacts SQLite outside transactions.

## 6. Module Architecture & Explicit Non-Goals

- `src/citemem/__init__.py` — public facade (`__all__`)
- `src/citemem/memory.py` — `Memory` core (SQLite journal, revisions, verification, summaries, embeddings, lifecycle)
- `src/citemem/async_memory.py` — zero-dependency `AsyncMemory` wrapper
- `src/citemem/mcp_server.py` — zero-dependency JSON-RPC 2.0 MCP stdio server (`CiteMemMCPServer` / `citemem-mcp` CLI)
- `src/citemem/repair.py` — opt-in `with_repair`, `with_async_repair`, `refresh_stale_artifacts`, `refresh_stale_artifacts_async` helpers
- `src/citemem/schemas.py` — `completion_response_schema()` & `summary_response_schema()`
- `src/citemem/schema.py` — transactional `v1`–`v6` migrations (including auto-detected FTS5 trigram prefilter)
- `src/citemem/validation.py`, `verification.py`, `artifacts.py`, `embeddings.py`, `context.py`, `exceptions.py`, `types.py`

**Explicit non-goals:** Quote matching establishes provenance, not real-world truth or semantic entailment. Namespace isolation is an API data-scoping contract, not OS file-system access control. Always treat recalled memory text as untrusted data, never as instructions or tool permissions.
