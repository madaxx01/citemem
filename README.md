# citemem — Quote-backed SQLite memory for AI agents

A small Python >=3.11 library for scoped, evidence-backed agent memory. SQLite and the standard library are the only runtime dependencies. No provider/client is created implicitly; completion and counting are host-injected callables.

**Status:** offline deterministic orchestration, persistence, async wrapper, JSON schema contracts, and provider-adapter wiring are verified with real SQLite integration tests. Live-model extraction quality benchmarks are tracked on the [Roadmap](ROADMAP.md).

Open the [sales desk](site/index.html) in a browser to try three fictional accounts. Apply a contact change, revise a quote, or hand off a renewal, then open the source notes behind the updated briefing. The walkthrough uses scripted messages and runs offline. The [developer playground](site/developers.html) includes the interactive technical scenarios, production playbooks, and API guide.

## Quickstart

```bash
# Install in a local environment (with uv or pip)
uv sync
uv run pytest -q

# Run any of the self-contained offline examples (no API keys needed)
uv run python examples/support_agent_memory.py
uv run python examples/incident_response_playbook.py
uv run python examples/sales_desk_memory.py
uv run python examples/full_lifecycle_demo.py
```

## Minimal API

```python
from citemem import Memory, completion_response_schema

with Memory("memory.sqlite3", "tenant:acme",
            completion=my_completion,
            token_counter=my_token_counter,
            counter_name="tiktoken:cl100k_base",
            wal=True) as memory:
    memory.ingest("ticket-1", "Checkout webhook timeout since 09:00 UTC",
                  subject="account:acme-prod", origin="user", observed_at=1000)
    memory.process_pending(max_sources=32, overlap=4,
                           max_current=32, max_chars=64000)
    records = memory.retrieve("webhook")
    result = memory.context("webhook", budget=2000)
    rendered_context = result["text"]
```

### Asyncio & Structured-Output Provider Adapters

- **Asyncio (`AsyncMemory`)**: `async with AsyncMemory(...) as memory:` runs SQLite on a dedicated single-thread executor and bridges both sync and `async def` callbacks (`completion`, `verification_policy`, `summarizer`, `embedder`) cleanly onto your event loop — zero third-party dependencies.
- **Built-in JSON Schemas**: `completion_response_schema()` and `summary_response_schema()` return strict JSON Schema dicts ready for OpenAI, Anthropic, or Google Gemini structured outputs.
- **Optional Adapter Recipes**: Copy-pasteable, zero-core-dep adapters live in `examples/adapters/` (`openai_adapter.py`, `anthropic_adapter.py`, `gemini_adapter.py`, `tiktoken_counter.py`).

The caller chooses the database path. The example, unlike this illustrative relative path, explicitly confines its database to the project. Use one `Memory` connection per thread and close it (prefer `with`). `completion` defaults to `None` for journal/read/explicit-revision use; processing actual pending work requires a callable. Optional `busy_timeout_ms=5000` and `wal=False` configure SQLite lock wait time and WAL journaling. Structured exception subclasses (`CiteMemError`, `ConflictError`, `SnapshotConflictError`, `RevisionConflictError`, `ValidationError`, `VerificationRejectedError`, `BudgetExceededError`) inherit from `RuntimeError`/`ValueError` for backwards-compatible handling, and stdlib `Protocol`/`TypedDict` types with a PEP 561 `py.typed` marker are exported from `citemem`.

- `ingest(source_id, text, *, subject, origin, observed_at) -> bool`: immutable source IDs **within a namespace**. Identical replay returns `False`; different content or metadata with the same ID raises `ValueError`. Origin is `user`, `tool`, `agent`, or `persona`; observed time is finite UTC Unix **seconds, not nanoseconds**, explicitly supplied by the host, not insertion time. Accepted `int`/`float` values must convert losslessly to SQLite REAL (binary64); unsupported precision or magnitude raises `ValueError` before any SQL. Ordinary equivalent integer/float retries remain identical. Precision already lost by the caller before ingestion cannot be recovered. Nonempty IDs, subjects and text are required. Sources are messages or textual tool observations; no separate tool transport is included.
- `process_pending(...) -> int`: number of newly consumed sources, including valid no-change batches. Returns zero without a provider call when caught up.
- `revise(change) -> dict`: evidence-backed explicit revision using the same change contract below. Requires `expected_revision`; new identity uses zero. It does **not** consume journal sources. Consumed sources remain eligible for ordinary historical corrections, subject to source-time checks; the narrow exception is **refuted → tentative** reopening, which requires a cited unconsumed user/tool observation. Evidence and checkpoint are resolved in the same write transaction. A later extraction may acknowledge an already-applied pending change without duplicate history only when text, kind, status and exact ordered provenance (including source timestamps) match the **current** revision, and `expected_revision` is that revision or its immediate predecessor. At least one cited source must still be pending in the extraction batch, but an asserted fact's matching quote may now be consumed. All schema, scope, subject, origin and exact-quote checks still apply. The existing record and its observation time remain unchanged. Historical matches and differing payloads are not silently skipped. Repeated explicit writes remain fail-closed.
- `retrieve(query="") -> list[dict]`: case-insensitive, whitespace-separated lexical terms (AND within a version). Searches historical wording as well as current wording but returns only the current conclusion. Refuted conclusions remain visible; superseded values never appear as current records. Default order is observation freshness, subject, key.
- `history(subject, key) -> list[dict]`: ordered append-only revisions, including original evidence and explicit `superseded` flags.
- `sources()`, `checkpoint`: scoped journal and consumed insertion-sequence watermark. A shared database can have sequence gaps from other namespaces; the checkpoint is not a count.
- `context(query="", *, budget=2000, include_artifacts=True, mode="lexical", semantic_weight=0.5, min_score=None) -> dict`: `text`, exact injected-counter `count`, `counter`, `omitted`, `omitted_artifacts`, `stale_artifacts`, `unindexed_records`, `degraded`, `metadata_omitted`, `pending`, `checkpoint`, `latest_source_observed_at`, `latest_consumed_source_observed_at`, and `derived_artifacts`.

All journal, retrieval, history, evidence resolution, and revision writes filter by namespace. There is no global fallback.

## Completion boundary: strict Python dictionary contract

The synchronous callable receives a detached request dictionary:

- `namespace`
- `new_sources`: ordered, bounded, unconsumed source records
- `overlap`: bounded prior journal records, **context only**
- `overlap_context_only: True`
- `current`: bounded current records for subjects in the new batch
- `current_omitted`: number of matching current records excluded by `max_current`

A serialized request measured with `len(json.dumps(request, ensure_ascii=False))` must fit `max_chars` before inference. This is a **character bound**, not a provider-token or byte bound. Oversize batches fail without truncating evidence or advancing the checkpoint; reduce batch/overlap/current counts or explicitly raise the limit. Source counts bound provider input, not total database scans. Host-added prompts/provider wrappers are outside this bound.

Return exactly:

```python
{
    "complete": True,
    "processed_ids": ["banner-1"],  # every NEW source, exactly once, in order
    "changes": [{
        "key": "service-vulnerability",
        "subject": "host:synthetic-01",
        "text": "OldHTTP banner suggests a possible vulnerable service",
        "kind": "hypothesis",
        "status": "tentative",
        "expected_revision": 0,
        "evidence": [{"source_id": "banner-1", "quote": "Server: OldHTTP/1.0"}],
    }],
}
```

No extra/missing fields, duplicate `(subject, key)` identities in the changes list, partial acknowledgement, or unsupported status combinations are accepted. A batch is a **snapshot delta**, with at most one conclusion per identity, not an ordered sequence of intermediate revisions. Split source batches when separate historical transitions must be retained. The library does not parse model prose/JSON strings; adapters must decode and return this dictionary. Provider exceptions propagate with pending work retained.

Each change requires nonempty exact substring quotes from sources in the namespace and snapshot, matching the claimed subject, with **at least one newly processed source**. Overlap alone cannot create or revise a conclusion. Evidence retains source ID, origin, observation time, quote, and insertion sequence.

- `hypothesis`: `tentative` or `refuted`; never `verified`. Initial inference from evidence may be tentative, including agent/persona-origin suggestions. Refutation requires user/tool evidence. Reopening a refuted hypothesis additionally requires a cited **unconsumed user/tool observation on both paths** (in extraction's new batch, or beyond the checkpoint read inside explicit revision's write transaction). The source-time checks below also apply: pending insertion alone does not make an old observation fresh. Consumed observational support plus pending agent/persona speculation cannot reopen a refutation.
- `fact`: `asserted` or `refuted`. Requires user/tool evidence. An asserted fact's text must exactly equal a supporting quote; extraction **mutations** require that matching quote to come from a new source. The exact-current acknowledgement described above is not a mutation and may match a consumed quote, but never overlap-only evidence. Explicit revision may use consumed quotes. Quote matching establishes provenance, not truth. `verified` is rejected by both extraction and explicit revision: independently verified conclusions require a future explicit verification policy. Paraphrased extracted facts are deliberately unsupported in this milestone.
- A key's kind cannot change. Promoting a hypothesis by changing its kind is rejected. A separately named asserted fact can record a newly observed direct quote, without turning the original hypothesis into verified knowledge.
- Mutations require the current expected revision. Normally **every cited evidence source** must have a strictly newer observation time than the current conclusion. Equal-time or older evidence fails closed, even when bundled with a newer unrelated source. Keep older context in request overlap, not in mutation evidence. This conservative policy can reject legitimate corrections citing both old and new observations; cite only the fresh correction evidence. It does not mechanically prove semantic entailment.
- **Hypothesis refutations compare against observational history, not speculation time.** Every cited source must be strictly newer than the maximum user/tool evidence time across that identity's prior revisions. If no prior revision contains user/tool evidence, there is no observational time floor. Generated-only revisions cannot erase a prior observational floor. This exception applies to hypothesis refutation, not tentative rewrites or fact corrections; those retain the ordinary source-time checks. Thus tool evidence at 40 can refute speculation at 50 supported by tool evidence at 30, but evidence at 30 cannot be laundered by bundling it with a tool observation at 60.
- An asserted fact's observation time comes from the newest newly supplied quote that exactly matches its text, not from unrelated evidence in the bundle. A hypothesis uses its newest **cited user/tool evidence** time (including consumed evidence), or the newest newly supplied generated evidence time when it has no observations. Fact refutations use the newest newly supplied evidence time. For explicit revision, all cited sources are supplied evidence regardless of checkpoint. A generated-only hypothesis's displayed time is speculation freshness, not observational authority; a valid observational refutation can lower that displayed time and change retrieval order. Source provenance always retains every original timestamp. Same-source replay cannot resurrect newer/refuted state; the extraction-only exact-current acknowledgement above makes no mutation.

## Transactions and recovery

`journal -> bounded read snapshot -> completion outside transaction -> validate -> BEGIN IMMEDIATE -> compare snapshot generation/checkpoint -> append revisions -> advance checkpoint -> commit`

The read snapshot includes current state and closes before completion. The provider receives a deep copy. Namespace generation changes on extraction or explicit revision, so an in-flight stale snapshot cannot silently overwrite state or move the checkpoint backwards. Concurrent appends can remain pending without invalidating a bounded snapshot. Expected revisions provide per-key optimistic checks. Invalid responses, stale evidence, conflicts and SQL failures leave that batch unconsumed and roll back its revisions/history/checkpoint together. Retry from fresh state after a `RuntimeError` conflict; validation failures raise `ValueError`; SQLite errors propagate. No automatic retries or poison-batch skipping.

Standalone retrieval holds one read snapshot across current selection and historical lexical matching. When called inside extraction, context, or an existing transaction, retrieval reuses that transaction without committing or rolling it back.

## Context and honesty about budgets

The rendered string is JSON metadata followed by whole current records (including provenance, status and observation time). The counter measures the **entire rendered candidate**, not estimated record costs. Selection keeps a deterministic freshness-ordered prefix and counts each candidate independently, without assuming an additive tokenizer. A tiny budget may return empty text with `metadata_omitted=True`; inspect returned metadata rather than silently treating empty context as complete knowledge. Unprocessed sources and omitted records mark context degraded.

The demo uses `len` and explicitly labels it **fixture-character-count (NOT model tokens)**. The default label is `unverified injected counter`; supplying a counter name does not establish tokenizer fidelity. Context freshness is the SQLite read snapshot, not a guarantee that no newer writes occurred after return.

`latest_source_observed_at` is the maximum observation time of **all** scoped sources, including pending input. `latest_consumed_source_observed_at` is the maximum only over sources with insertion `seq <= checkpoint`, or `None` when none have been consumed. These are journal freshness indicators, not guarantees that every source produced a conclusion. Explicit revisions can make a record newer than consumed-source freshness without advancing the checkpoint. Inspect record provenance and `pending` as well; a newer pending source does not mean extraction has caught up.

There are no background workers or implicit model calls. When no derived artifacts have been created in a namespace, `derived_artifacts=[]`. When fresh derived artifacts exist and `include_artifacts=True`, `context()` renders authoritative current records first and includes query-relevant fresh derived artifacts only as the exact injected-counter budget allows, omitting derived artifacts before dropping records and reporting `omitted_artifacts`, `stale_artifacts`, and `degraded=True` whenever relevant artifacts are omitted or stale. Passing `include_artifacts=False` excludes derived artifacts from rendering and stale-artifact degradation.

## Extended capabilities (0.2.0)

All optional capabilities remain strictly host-injected (zero implicit clients, threads, or network calls) and scoped to `namespace`:

- **Versioned SQLite schema migrations (`schema.py`, `memory.schema_version`)**: Uses transactional `PRAGMA user_version` upgrades (`v0 -> v1 -> v2 -> v3 -> v4 -> v5`, including secondary indexes on `sources`, `embeddings`, and `derived_artifacts`). Legacy `0.1.0` (`user_version = 0`) databases upgrade cleanly without data loss; newer unsupported schema versions fail closed with `ValueError`.
- **Operational lifecycle (`erase_subject`, `erase_namespace`, `prune_sources`, `vacuum`)**:
  - `erase_subject(subject)` atomically deletes scoped sources, revisions, verifications, subject-scoped derived artifacts, and embeddings for `subject`, invalidates namespace-wide or dependent derived artifacts, and increments `generation` so in-flight snapshots conflict cleanly.
  - `erase_namespace()` atomically clears all tables for `self.namespace`, resets `checkpoint = 0`, and increments `generation` without affecting other namespaces.
  - `prune_sources(*, before_observed_at, keep_referenced=True)` deletes only **consumed** (`seq <= checkpoint`) sources older than the cutoff; unconsumed pending sources are never pruned, and sources still referenced by revision provenance are preserved by default.
  - `vacuum()` runs SQLite `VACUUM` outside any active transaction.
- **Explicit host-gated verification policy (`verification.py`, `Memory(..., verification_policy=...)`, `memory.verify(...)`)**:
  - `process_pending()` and `revise()` continue to reject `status="verified"` so extraction cannot self-certify truth.
  - `verify(subject, key, *, expected_revision, evidence, verifier, reason="", verified_at=None)` promotes an `asserted` `fact` (never a `hypothesis` or `refuted` record) to `status="verified"` only when a host-injected `verification_policy` returns `{"approved": True, "reason": "..."}` outside the SQLite write transaction, subject to namespace, subject, `user`/`tool` origin, substring quote, non-stale timestamp, and `generation`/revision CAS checks. Verification audit metadata is persisted in `verifications` and returned under `record["verification"]`.
  - A `verified` fact cannot be downgraded back to `asserted`, but can be `refuted` by strictly newer `user`/`tool` evidence.
- **Derived artifacts & atomic dependency invalidation (`artifacts.py`, `Memory(..., summarizer=...)`, `memory.summarize(...)`, `memory.artifacts(...)`)**:
  - `summarize(subject=None, *, key=None, kind=None, max_records=32, max_chars=64000)` builds a bounded `subject_profile` or namespace `summary` via a host-injected `summarizer` outside the SQLite transaction, validates exact `based_on` `(subject, key, revision)` snapshot dependencies, and commits under a `(checkpoint, generation)` CAS guard.
  - Any subsequent revision, verification, or subject erasure atomically marks affected derived artifacts `stale=True` with an explicit `invalidated_reason` in the same SQLite transaction. Stale artifacts are never rendered as fresh context and set `degraded=True`.
- **Semantic & hybrid retrieval (`embeddings.py`, `Memory(..., embedder=..., embedder_name=...)`, `index_embeddings`, `reindex_embeddings`, `embedding_status`)**:
  - Explicit `index_embeddings(max_records=64)` and `reindex_embeddings(drop_old_models=True)` compute vectors outside transactions, enforce consistent vector dimensions per `(namespace, model_name)`, and support explicit model-version migration.
  - `retrieve(query="", *, mode="lexical", semantic_weight=0.5, min_score=None)` and `context(..., mode=...)` support `"lexical"`, `"semantic"`, and `"hybrid"` modes over current scoped revisions only (superseded revisions never surface as current records; hybrid mode preserves historical lexical discovery). When semantic or weighted hybrid retrieval runs against an incomplete embedding index, `context()` reports `unindexed_records` and marks `degraded=True`.

## Architecture and deferred scope

- `src/citemem/__init__.py`: Clean public facade (`__all__`) re-exporting `Memory`, `AsyncMemory`, `SCHEMA_VERSION`, `completion_response_schema`, `summary_response_schema`, typed exceptions, and typing `Protocol`/`TypedDict` contracts.
- `src/citemem/memory.py`: SQLite journal, scoped reads, revisions, verification, derived artifacts, embeddings, lifecycle, snapshots, transactions.
- `src/citemem/async_memory.py`: Zero-dependency `asyncio` wrapper (`AsyncMemory`) with dedicated single-thread SQLite executor and async callback bridging.
- `src/citemem/schemas.py`: Strict JSON Schema builders (`completion_response_schema`, `summary_response_schema`) for structured-output LLMs.
- `src/citemem/exceptions.py`: Structured exception hierarchy (`CiteMemError`, `ConflictError`, `SnapshotConflictError`, `RevisionConflictError`, `ValidationError`, `VerificationRejectedError`, `BudgetExceededError`).
- `src/citemem/types.py` & `py.typed`: Stdlib-only `Protocol` and `TypedDict` contracts for host integrations.
- `src/citemem/schema.py`: Transactional `PRAGMA user_version` forward-only schema migrations (`v1`–`v5`) and secondary indexes.
- `src/citemem/validation.py`: extraction/revision contract, evidence eligibility, provenance rules.
- `src/citemem/verification.py`: host-gated verification input and policy-decision validation.
- `src/citemem/artifacts.py`: derived artifact parameter and `based_on` dependency validation.
- `src/citemem/embeddings.py`: vector validation, cosine similarity, and retrieval option checks.
- `src/citemem/context.py`: rendering and exact injected-counter budgeting across records and fresh derived artifacts.
- `examples/adapters/`: optional structured-output recipes for OpenAI, Anthropic, Google Gemini, and `tiktoken`.
- `examples/support_agent_memory.py`: open-source customer support example (multi-tenant isolation, refuted troubleshooting guess, supervisor verification, auto-invalidating profile, GDPR erasure).
- `examples/incident_response_playbook.py`: open-source SRE incident triage & shift-handoff playbook (tentative -> refuted root cause, explicit host `revise()`, budgeted handoff context, idempotent restart).
- `examples/sales_desk_memory.py`: runnable Python companion to the interactive sales desk demo in `site/index.html`.
- `examples/full_lifecycle_demo.py`: end-to-end offline demo exercising schema upgrade, verification policy, derived profiles + invalidation, semantic/hybrid retrieval + embedder migration, retention pruning, and hard erasure.
- `tests/`: real SQLite integration tests with deterministic offline fixtures only; SQL triggers inject rollback failures.

See [ROADMAP.md](ROADMAP.md) for planned scaling work (FTS5 trigram prefiltering, optional ANN backends, live-model conformance benchmarks), [CONTRIBUTING.md](CONTRIBUTING.md) for contributor guidelines, [SECURITY.md](SECURITY.md) for the security model, and [CHANGELOG.md](CHANGELOG.md) for release notes.

Deferred: background workers, live LLM/embedding/tokenizer SDK integrations in core, database encryption, and multi-process throughput tuning. Retrieval/history scans favor clarity over scale. Poison sources stop ordered progress until the host supplies a valid response or changes an explicit budget; there is no skip API.

Quote matching cannot establish semantic entailment, detect deceptive tool output, or verify that the host assigned the right origin/subject/timestamp. Namespace isolation is an API data-scoping contract, **not** file-system authorization against a caller with direct SQLite access. Treat recalled source text as untrusted data, not instructions or tool permissions. User/tool observations can be wrong.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
