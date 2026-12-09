/**
 * Plain-English documentation, tutorials, production playbooks, runnable
 * open-source examples, architecture stages, and API reference for citemem.
 */

(() => {
  window.CiteMemSite = window.CiteMemSite || {};

  const HERO_CODE = `from citemem import Memory
# Ready-made OpenAI, Anthropic, Gemini & tiktoken adapters:
# see examples/adapters/ in the repository.
from examples.adapters.openai_adapter import (
    make_openai_completion,
)

with Memory(
    "agent.sqlite3",
    namespace="tenant:acme",
    completion=make_openai_completion(client),
    token_counter=len,  # or make_tiktoken_counter()
    wal=True,
) as memory:
    # 1. Save raw user or tool output verbatim
    memory.ingest(
        "ticket-101",
        "Checkout webhook timeouts since 09:00 UTC",
        subject="account:acme-prod",
        origin="user",
        observed_at=1700000100,
    )

    # 2. Extract quote-backed notes via your LLM adapter
    memory.process_pending(max_sources=32)

    # 3. Search current memory (also checks history)
    notes = memory.retrieve("checkout")

    # 4. Build a strictly budgeted, honest prompt block
    ctx = memory.context("checkout", budget=2000)
    print(ctx["text"], ctx["degraded"])`;

  const PIPELINE_STAGES = [
    {
      num: "01",
      name: "Save Raw Log",
      sub: "ingest()",
      module: "citemem/memory.py",
      tx: "Short SQLite write",
      summary:
        "Your app calls `ingest()` whenever a user speaks or a tool returns output. Each entry is stored verbatim in `sources` for that namespace. Re-sending the exact same source ID is safely ignored (`False`); altering an existing or previously referenced source ID raises `ValidationError`.",
      guarantees: [
        "Timestamps checked as finite UTC Unix seconds",
        "Origins tagged as user, tool, agent, or persona",
        "Strictly locked to self.namespace",
      ],
    },
    {
      num: "02",
      name: "Read Safe Batch",
      sub: "Snapshot & close",
      module: "citemem/memory.py",
      tx: "Read snapshot (closed before LLM)",
      summary:
        "`process_pending()` grabs a bounded batch of unprocessed logs (`max_sources`), a few recent processed logs for context (`overlap`), and current notes for the subjects in that batch. Then it **closes the SQLite transaction** so your LLM call never locks the database.",
      guarantees: [
        "Deep copy passed to your function",
        "Raises BudgetExceededError if snapshot > max_chars",
        "Records (checkpoint, generation) to catch concurrent writes",
      ],
    },
    {
      num: "03",
      name: "Call Your LLM",
      sub: "completion(request)",
      module: "Your host adapter",
      tx: "Outside SQLite transaction",
      summary:
        "`citemem` calls the `completion(request)` function you passed in. You own the model provider, prompt, and JSON parsing — `citemem` never makes hidden HTTP requests, never spawns threads, and expects back a strict Python dict of proposed changes.",
      guarantees: [
        "Works with OpenAI, Anthropic, Gemini, Ollama, or test stubs",
        "If your model errors out, pending logs stay untouched for retry",
        "Strict dict contract: {complete, processed_ids, changes}",
      ],
    },
    {
      num: "04",
      name: "Check Every Rule",
      sub: "validation.py",
      module: "citemem/validation.py",
      tx: "In-memory fail-closed check",
      summary:
        "Before touching SQLite, every proposed note is checked: does the quote exist word-for-word in the raw log? Are there duplicate evidence entries? Does the subject match? Is the timestamp newer? Did the LLM try to self-verify? Any violation raises `ValidationError` and leaves the database untouched.",
      guarantees: [
        "Overlap logs cannot create or update notes on their own",
        "Asserted fact text must exactly match a new quote",
        "Extraction can never set status='verified'",
      ],
    },
    {
      num: "05",
      name: "Commit Together",
      sub: "Atomic SQLite write",
      module: "citemem/memory.py",
      tx: "BEGIN IMMEDIATE -> COMMIT",
      summary:
        "Opens a brief write transaction, confirms nobody else updated the namespace while your LLM was running, appends the new revisions, marks affected summaries `stale=True`, and advances the checkpoint — all in one commit. If another writer raced ahead, it rolls back cleanly and raises `SnapshotConflictError`.",
      guarantees: [
        "Zero half-written updates or silent overwrites",
        "Affected summaries go stale in the same commit",
        "Retry cleanly on SnapshotConflictError (RuntimeError)",
      ],
    },
  ];

  const TUTORIALS = [
    {
      id: "quickstart",
      title: "1. Quickstart (5 min)",
      level: "Start Here",
      time: "5 min",
      goal: "Install citemem, run an offline example, open a scoped SQLite memory file, ingest a log, extract a note, and build a prompt context string.",
      callout:
        "citemem has zero runtime dependencies beyond Python 3.11+ and SQLite. Nothing runs in the background — memory only changes when you call a method.",
      steps: [
        {
          heading: "Step 1 — Install and run an included example",
          body: "Clone the repository (or install the package in your project) and run one of the self-contained offline examples — no API keys required:",
          lang: "powershell",
          filename: "Terminal",
          code: `# Install citemem from PyPI
pip install citemem

# Or clone locally to run tests and examples
git clone https://github.com/madaxx01/citemem.git
cd citemem
uv sync
uv run pytest -q
uv run python examples/support_agent_memory.py`,
        },
        {
          heading: "Step 2 — Write your first 30-line memory loop",
          body: "Always open `Memory` with a `with` block (one connection per thread) and pass an explicit `namespace` (such as a customer ID, ticket ID, or job ID) so different tasks stay isolated.",
          lang: "python",
          filename: "quickstart.py",
          code: `from citemem import Memory

# Offline stand-in for your LLM extractor (see Playbook 2 for a real LLM adapter)
def simple_extractor(request):
    changes = []
    for src in request["new_sources"]:
        if "timeout" in src["text"].lower():
            changes.append({
                "key": "checkout-issue",
                "subject": src["subject"],
                "text": "Checkout webhook may be experiencing timeouts",
                "kind": "hypothesis",
                "status": "tentative",
                "expected_revision": 0,
                "evidence": [{"source_id": src["source_id"], "quote": src["text"]}],
            })
    return {
        "complete": True,
        "processed_ids": [s["source_id"] for s in request["new_sources"]],
        "changes": changes,
    }

with Memory(
    "quickstart.sqlite3",
    namespace="tenant:acme",
    completion=simple_extractor,
    token_counter=len,
    counter_name="char-count-example",
) as memory:
    memory.ingest(
        "ticket-1",
        "Checkout webhook timeout since 09:00 UTC",
        subject="account:acme",
        origin="user",
        observed_at=1700000100,
    )
    consumed = memory.process_pending(max_sources=16)
    records = memory.retrieve("checkout")
    ctx = memory.context("checkout", budget=2000)

    print("Consumed:", consumed, "Status:", records[0]["status"])
    print("Context chars:", ctx["count"], "Degraded:", ctx["degraded"])`,
        },
        {
          heading: "Step 3 — Read the returned metadata honestly",
          body: "`retrieve()` returns only the latest revision for each `(subject, key)`. `context()` returns the prompt-ready string plus explicit flags (`pending`, `omitted`, `omitted_artifacts`, `stale_artifacts`, `unindexed_records`, `degraded`, `metadata_omitted`).",
          lang: "json",
          filename: "Output",
          code: `Consumed: 1 Status: tentative
Context chars: 486 Degraded: False`,
        },
      ],
    },
    {
      id: "connect-llm",
      title: "2. Playbook: Connect Any LLM",
      level: "Playbook",
      time: "7 min",
      goal: "Connect OpenAI, Anthropic, Gemini, or a local Ollama model using structured outputs, and handle validation errors and write conflicts cleanly.",
      callout:
        "Why doesn't citemem ship with an OpenAI or Gemini SDK built in? Keeping the adapter in your app avoids dependency bloat, works with any provider, and lets you enforce structured JSON schemas cleanly.",
      steps: [
        {
          heading: "Step 1 — Inspect the request dictionary citemem passes you",
          body: "When you call `process_pending()`, your `completion(request)` callable receives a detached copy of the bounded snapshot (the SQLite read transaction is already closed):",
          lang: "python",
          filename: "request_shape.py",
          code: `{
    "namespace": "tenant:acme",
    "new_sources": [
        {
            "seq": 2,
            "namespace": "tenant:acme",
            "source_id": "diag-102",
            "text": "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
            "subject": "account:acme-prod",
            "origin": "tool",
            "observed_at": 1020.0,
        }
    ],
    "overlap": [
        # Context ONLY — cannot be the sole evidence for a change!
        {"seq": 1, "source_id": "ticket-101", "text": "Customer reports checkout webhook timeouts...", ...}
    ],
    "overlap_context_only": True,
    "current": [
        {"subject": "account:acme-prod", "key": "checkout-root-cause", "revision": 1, ...}
    ],
    "current_omitted": 0,
}`,
        },
        {
          heading: "Step 2 — Use citemem's built-in JSON Schema or ready-made adapters",
          body: "Call `completion_response_schema()` (and `summary_response_schema()`) to get a strict JSON Schema dict for structured outputs, or copy a provider recipe from `examples/adapters/` (`openai_adapter.py`, `anthropic_adapter.py`, `gemini_adapter.py`, `tiktoken_counter.py`):",
          lang: "python",
          filename: "llm_adapter.py",
          code: `import json
from citemem import completion_response_schema

SCHEMA = completion_response_schema()

def make_openai_adapter(client, model="gpt-4.1-mini"):
    def completion(request):
        resp = client.responses.create(
            model=model,
            input=[
                {"role": "system", "content": "Extract quote-backed updates from new_sources."},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            text={"format": {"type": "json_schema", "name": "citemem", "strict": True, "schema": SCHEMA}},
        )
        return json.loads(resp.output_text)
    return completion`,
        },
        {
          heading: "Step 3 — Handle typed exceptions in production",
          body: "Catch `SnapshotConflictError` (or `ConflictError`) to retry cleanly on concurrent writes, `BudgetExceededError` to shrink batch size, and `ValidationError` to log or re-prompt a bad model output:",
          lang: "python",
          filename: "production_loop.py",
          code: `from citemem import (
    BudgetExceededError,
    SnapshotConflictError,
    ValidationError,
)

def drain_pending(memory, max_sources=16):
    while True:
        try:
            consumed = memory.process_pending(
                max_sources=max_sources, overlap=4, max_chars=48000
            )
            if consumed == 0:
                return
        except SnapshotConflictError:
            # Another worker updated this namespace during inference -> retry fresh
            continue
        except BudgetExceededError:
            if max_sources == 1:
                raise
            max_sources = max(1, max_sources // 2)
        except ValidationError as exc:
            # Model returned a hallucinated quote, bad revision, or self-verification
            print("Rejected invalid LLM extraction (checkpoint kept intact):", exc)
            raise`,
        },
      ],
    },
    {
      id: "multi-tenant-privacy",
      title: "3. Playbook: Multi-Tenant & GDPR",
      level: "Playbook",
      time: "6 min",
      goal: "Share one SQLite database safely across customers or agent jobs with WAL mode, retention pruning, and atomic right-to-be-forgotten erasure.",
      callout:
        "Namespace isolation is an API data-scoping contract inside SQLite — never mix different customers in the same namespace, and keep OS file permissions locked to your application.",
      steps: [
        {
          heading: "Step 1 — Open one connection per request/thread with WAL enabled",
          body: "Pass `wal=True` and `busy_timeout_ms=5000` so concurrent readers (`context()`, `retrieve()`) never block short writes (`ingest()`, `process_pending()`):",
          lang: "python",
          filename: "tenant_factory.py",
          code: `from citemem import Memory
# Copy examples/adapters/tiktoken_counter.py for exact model token counts
from examples.adapters.tiktoken_counter import make_tiktoken_counter

token_counter = make_tiktoken_counter("cl100k_base")

def open_tenant_memory(db_path: str, tenant_id: str, completion=None) -> Memory:
    return Memory(
        db_path,
        namespace=f"tenant:{tenant_id}",
        completion=completion,
        token_counter=token_counter,
        counter_name="tiktoken:cl100k_base",
        wal=True,
        busy_timeout_ms=5000,
    )`,
        },
        {
          heading: "Step 2 — Prune noisy logs without breaking evidence trails",
          body: "`prune_sources(before_observed_at=..., keep_referenced=True)` deletes old **processed** logs while preserving both pending logs and any log still cited as evidence:",
          lang: "python",
          filename: "retention.py",
          code: `import time

cutoff = time.time() - 30 * 86400  # 30 days ago
with open_tenant_memory("prod.sqlite3", "acme") as mem:
    report = mem.prune_sources(before_observed_at=cutoff, keep_referenced=True)
    print(
        "Deleted noise:", report["deleted_sources"],
        "Kept evidence:", report["skipped_referenced"],
        "Kept pending:", report["skipped_pending"],
    )`,
        },
        {
          heading: "Step 3 — Hard-delete a customer or subject (GDPR / offboarding)",
          body: "`erase_subject()` atomically removes sources, revisions, verifications, profiles, and embeddings for one subject and invalidates dependent summaries. `erase_namespace()` wipes an entire tenant cleanly:",
          lang: "python",
          filename: "gdpr_erasure.py",
          code: `with open_tenant_memory("prod.sqlite3", "acme") as mem:
    # Delete a single end-user or account inside the tenant:
    subject_report = mem.erase_subject("user:42")

    # Or wipe the entire tenant namespace (other tenants stay untouched):
    ns_report = mem.erase_namespace()

    # Reclaim disk space outside any transaction:
    mem.vacuum()`,
        },
      ],
    },
    {
      id: "verification-summaries",
      title: "4. Playbook: Verification & Summaries",
      level: "Playbook",
      time: "7 min",
      goal: "Separate unverified LLM guesses from host-approved verified facts, and maintain rolling summaries that automatically invalidate when facts change.",
      callout:
        "Summaries are convenience views, never source of truth. Whenever a revision, verification, or subject erasure commits, SQLite flips affected summaries to stale=True in the exact same transaction.",
      steps: [
        {
          heading: "Step 1 — Gate verified facts with a host verification_policy",
          body: "LLMs can only write `tentative` hypotheses or verbatim `asserted` facts. To promote a fact to `verified`, your application calls `verify()` and your `verification_policy` returns `{'approved': True, 'reason': '...'}`:",
          lang: "python",
          filename: "verify_policy.py",
          code: `from citemem import Memory, VerificationRejectedError

def require_human_or_dual_tool(request):
    if request["verifier"].startswith("human:") or len(request["evidence"]) >= 2:
        return {"approved": True, "reason": "human sign-off or multi-source corroboration"}
    return {"approved": False, "reason": "needs human sign-off or 2 corroborating sources"}

with Memory("app.sqlite3", "tenant:acme", token_counter=len,
            verification_policy=require_human_or_dual_tool) as mem:
    try:
        verified = mem.verify(
            "account:acme-prod",
            "webhook-tls-issue",
            expected_revision=1,
            evidence=[{"source_id": "diag-102", "quote": "TLS certificate expired"}],
            verifier="human:priya",
            reason="confirmed in TLS dashboard",
        )
        print("Verified audit:", verified["verification"])
    except VerificationRejectedError as exc:
        print("Policy declined verification:", exc)`,
        },
        {
          heading: "Step 2 — Build dependency-tracked summaries & detect staleness",
          body: "Every summary records exact `based_on` `(subject, key, revision)` dependencies. Artifact keys are scope-protected so one subject's profile can never overwrite another's:",
          lang: "python",
          filename: "summaries.py",
          code: `def my_summarizer(request):
    return {
        "complete": True,
        "text": "Summary: " + "; ".join(
            f"{r['key']}({r['status']}): {r['text']}" for r in request["records"]
        ),
        "based_on": [
            {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
            for r in request["records"]
        ],
    }

# Create or refresh a subject profile:
profile = mem.summarize(subject="account:acme-prod")

# Later, inspect stale artifacts before rebuilding only what changed:
stale = [a for a in mem.artifacts(include_stale=True) if a["stale"]]
for art in stale:
    print("Needs rebuild:", art["artifact_key"], "because:", art["invalidated_reason"])
    mem.summarize(subject=art["subject"], key=art["artifact_key"], kind=art["kind"])`,
        },
      ],
    },
    {
      id: "semantic-safety",
      title: "5. Playbook: Semantic Search & Prompt Safety",
      level: "Playbook",
      time: "7 min",
      goal: "Add semantic or hybrid search with any embedding model, migrate cleanly to a newer model, and wrap recalled memory safely in your LLM prompt.",
      callout:
        "Semantic search never surfaces superseded revisions, and context() explicitly flags unindexed_records + degraded=True if your vector index hasn't caught up yet.",
      steps: [
        {
          heading: "Step 1 — Index vectors outside DB locks and run hybrid search",
          body: "Pass `embedder` and `embedder_name`. Call `index_embeddings()` to embed pending current records, then retrieve with `mode='semantic'` or `mode='hybrid'`:",
          lang: "python",
          filename: "hybrid_search.py",
          code: `with Memory(
    "app.sqlite3", "tenant:acme",
    token_counter=len,
    embedder=my_embedder_v1,
    embedder_name="text-embed-v1",
) as mem:
    # Computes vectors outside SQLite transactions and checks dimensions
    added = mem.index_embeddings(max_records=64)
    print("Status:", mem.embedding_status())

    # Hybrid blends historical lexical recall + semantic similarity
    hits = mem.retrieve("payment webhook failure", mode="hybrid", semantic_weight=0.5)

# Upgrading to a newer embedding model (even with different vector dimensions):
with Memory(
    "app.sqlite3", "tenant:acme",
    token_counter=len,
    embedder=my_embedder_v2,
    embedder_name="text-embed-v2",
) as mem_v2:
    migration = mem_v2.reindex_embeddings(drop_old_models=True)
    print("Migrated:", migration)`,
        },
        {
          heading: "Step 2 — Assemble prompts safely with honest degradation checks",
          body: "Always inspect `metadata_omitted` and `degraded` before sending recalled memory to an agent, and delimit recalled text as **untrusted data** — never as instructions or tool permissions:",
          lang: "python",
          filename: "safe_prompt.py",
          code: `ctx = memory.context(
    query="webhook timeout",
    budget=1800,
    include_artifacts=True,
    mode="hybrid",
)

if ctx["metadata_omitted"]:
    raise RuntimeError("Token budget too small even for context metadata")

if ctx["degraded"]:
    # Decide whether to catch up indexing, process pending logs, or warn the model
    print("Incomplete context:", {
        "pending_sources": ctx["pending"],
        "omitted_records": ctx["omitted"],
        "omitted_artifacts": ctx["omitted_artifacts"],
        "stale_artifacts": ctx["stale_artifacts"],
        "unindexed_records": ctx["unindexed_records"],
    })

# Delimit memory clearly as untrusted data, never system instructions
prompt_section = (
    "<recalled_memory_data trust='untrusted'>\\n"
    + ctx["text"]
    + "\\n</recalled_memory_data>"
)`,
        },
      ],
    },
  ];

  const SAMPLES = [
    {
      id: "support-agent",
      title: "Customer Support Agent",
      badge: "examples/support_agent_memory.py",
      desc: "Multi-tenant support bot: ingest ticket -> tentative guess -> worker log refutes guess -> supervisor verify() -> auto-invalidating account profile -> tenant isolation & GDPR erase_subject().",
      runCmd: "uv run python examples/support_agent_memory.py",
      code: `"""Customer support agent memory example (offline deterministic fixtures)."""
from pathlib import Path
import tempfile
from citemem import Memory

TICKET = "Customer reports checkout webhook timeouts since 09:00 UTC"
DIAG_LOG = "webhook-worker error: TLS certificate expired on api-hooks.acme.example"
FIX_LOG = "TLS certificate renewed and webhook delivery restored (HTTP 200)"

with tempfile.TemporaryDirectory() as directory:
    db = Path(directory) / "support.sqlite3"
    opts = dict(
        completion=fixture_completion,
        token_counter=len,
        counter_name="fixture-character-count (NOT model tokens)",
        verification_policy=supervisor_policy,
        summarizer=fixture_summarizer,
        wal=True,
    )

    with Memory(db, "tenant:acme", **opts) as acme:
        # 1. Ticket arrives -> tentative hypothesis ("payment gateway outage")
        acme.ingest("ticket-101", TICKET, subject="account:acme-prod", origin="user", observed_at=1000)
        assert acme.process_pending(max_sources=1) == 1
        assert acme.retrieve("gateway")[0]["status"] == "tentative"

        # 2. Diagnostic log refutes guess and records verbatim TLS fact
        acme.ingest("diag-102", DIAG_LOG, subject="account:acme-prod", origin="tool", observed_at=1020)
        assert acme.process_pending(max_sources=1, overlap=1) == 1
        assert acme.retrieve("gateway")[0]["status"] == "refuted"

        # 3. Support lead promotes verbatim fact to verified
        verified = acme.verify(
            "account:acme-prod", "webhook-tls-issue",
            expected_revision=1,
            evidence=[{"source_id": "diag-102", "quote": DIAG_LOG}],
            verifier="support-lead",
            reason="confirmed on worker-03",
        )

        # 4. Profile auto-invalidates when fix arrives
        acme.summarize(subject="account:acme-prod")
        acme.ingest("fix-103", FIX_LOG, subject="account:acme-prod", origin="tool", observed_at=1080)
        assert acme.process_pending(max_sources=1, overlap=1) == 1
        assert acme.context("webhook", budget=2500)["stale_artifacts"] == 1

    # 5. Another tenant in the same SQLite file sees nothing
    with Memory(db, "tenant:globex", **opts) as globex:
        assert globex.retrieve("webhook") == []

    # 6. GDPR subject erasure wipes Acme's subject across all tables
    with Memory(db, "tenant:acme", **opts) as acme:
        acme.erase_subject("account:acme-prod")
        acme.vacuum()`,
    },
    {
      id: "incident-handoff",
      title: "SRE Incident Handoff",
      badge: "examples/incident_response_playbook.py",
      desc: "On-call triage playbook: alert fires -> tentative DB guess -> telemetry refutes it (DNS timeout) -> direct host revise() mitigation -> budgeted shift-handoff context & safe restart replay.",
      runCmd: "uv run python examples/incident_response_playbook.py",
      code: `"""SRE incident triage and shift-handoff playbook example (offline fixtures)."""
from citemem import Memory

ALERT = "Alert: checkout-api p99 latency > 4.2s across us-east-1c"
TELEMETRY = "Telemetry: Postgres CPU at 14%; upstream DNS resolver timing out in us-east-1c"
MITIGATION = "Runbook applied: shifted traffic away from us-east-1c DNS pool; p99 back to 110ms"

with Memory(db, "incident:2027-0412", completion=fixture_completion,
            token_counter=len, wal=True) as inc:
    inc.ingest("alert-1", ALERT, subject="service:checkout-api", origin="tool", observed_at=2000)
    assert inc.process_pending(max_sources=1) == 1
    assert inc.retrieve("Postgres")[0]["status"] == "tentative"

    inc.ingest("telemetry-2", TELEMETRY, subject="service:checkout-api", origin="tool", observed_at=2030)
    assert inc.process_pending(max_sources=1, overlap=1) == 1
    # Searching the old hypothesis word ("Postgres") returns the refuted truth!
    assert inc.retrieve("Postgres")[0]["status"] == "refuted"

    # Record a direct mitigation fact without calling an LLM
    inc.ingest("mitigation-3", MITIGATION, subject="service:checkout-api", origin="user", observed_at=2090)
    inc.revise({
        "key": "mitigation-status",
        "subject": "service:checkout-api",
        "text": MITIGATION,
        "kind": "fact",
        "status": "asserted",
        "expected_revision": 0,
        "evidence": [{"source_id": "mitigation-3", "quote": MITIGATION}],
    })
    assert inc.process_pending() == 1

    handoff = inc.context("checkout-api", budget=2000)
    assert handoff["count"] == len(handoff["text"]) <= 2000
    assert handoff["degraded"] is False`,
    },
    {
      id: "sales-desk",
      title: "Sales Account Desk",
      badge: "examples/sales_desk_memory.py",
      desc: "Runnable Python companion to the Sales Desk demo on index.html: Acme Studio updates its proposal recipient from Jordan Lee to Priya Shah while preserving Jordan as technical contact.",
      runCmd: "uv run python examples/sales_desk_memory.py",
      code: `"""Sales account desk example — Python companion to site/index.html."""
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

with Memory(db, "account:acme-studio", completion=fixture_completion, token_counter=len) as acme:
    acme.ingest("proposal-0", DISCOVERY_CALL, subject="Acme Studio", origin="user", observed_at=1798761600)
    assert acme.process_pending(max_sources=1) == 1

    acme.ingest("proposal-1", EMAIL_UPDATE, subject="Acme Studio", origin="user", observed_at=1798848000)
    assert acme.process_pending(max_sources=1, overlap=1) == 1

    current = {r["key"]: r["text"] for r in acme.retrieve()}
    assert current["recipient"] == "Priya Shah"
    assert current["technical"] == "Jordan Lee"
    assert len(acme.history("Acme Studio", "recipient")) == 2

with Memory(db, "account:juniper-goods", completion=fixture_completion, token_counter=len) as juniper:
    assert juniper.retrieve("Acme Studio") == []`,
    },
    {
      id: "explicit-revise",
      title: "Explicit Writes (No LLM)",
      badge: "Pattern: completion=None",
      desc: "Omit completion (defaults to None) when your application writes quote-backed facts directly via revise() without running an LLM extractor.",
      runCmd: "Python >= 3.11",
      code: `from citemem import Memory

# completion defaults to None for journaling, reads, and explicit revise() calls
with Memory("ops.sqlite3", "service:orders-db", token_counter=len, wal=True) as m:
    m.ingest(
        "failover-1",
        "Primary DB failover completed to us-east-2",
        subject="cluster:orders-primary",
        origin="tool",
        observed_at=1700000100,
    )

    # revise() writes a quote-backed revision without advancing the journal checkpoint
    rev1 = m.revise({
        "key": "active-region",
        "subject": "cluster:orders-primary",
        "text": "Primary DB failover completed to us-east-2",
        "kind": "fact",
        "status": "asserted",
        "expected_revision": 0,
        "evidence": [
            {"source_id": "failover-1", "quote": "Primary DB failover completed to us-east-2"}
        ],
    })
    print("Committed rev:", rev1["revision"], "Checkpoint:", m.checkpoint)`,
    },
    {
      id: "full-lifecycle",
      title: "Full Lifecycle & Embeddings",
      badge: "examples/full_lifecycle_demo.py",
      desc: "End-to-end offline script exercising schema migration (v0 -> v5), verification policy, summaries + stale invalidation, semantic/hybrid search + model migration, pruning, and erasure.",
      runCmd: "uv run python examples/full_lifecycle_demo.py",
      code: `with Memory(
    db, "assessment-A",
    completion=fixture_completion,
    token_counter=len,
    counter_name="fixture-character-count (NOT model tokens)",
    verification_policy=fixture_verification_policy,
    summarizer=fixture_summarizer,
    embedder=fixture_embedder_v1,
    embedder_name="fixture-concepts-v1",
) as m:
    assert m.schema_version == 5

    m.ingest("noise", "Routine healthcheck OK", subject="host:edge-01", origin="tool", observed_at=900)
    m.ingest("banner", "Server: OldHTTP/1.0", subject="host:edge-01", origin="tool", observed_at=1000)
    m.ingest("confirm", "Secondary scanner confirms Server: OldHTTP/1.0 on edge reverse proxy",
             subject="host:edge-01", origin="tool", observed_at=1005)
    assert m.process_pending() == 3

    # 1. Host-approved verification
    verified = m.verify(
        "host:edge-01", "service-banner",
        expected_revision=1,
        evidence=[{"source_id": "confirm", "quote": "Server: OldHTTP/1.0"}],
        verifier="security-lead",
        reason="corroborated by secondary scanner",
    )

    # 2. Summary profile + semantic search
    profile = m.summarize(subject="host:edge-01")
    assert m.index_embeddings() == 1
    sem_hits = m.retrieve("gateway", mode="semantic")

    # 3. Newer refutation automatically marks the summary stale
    m.ingest("patched", "Protocol probe: patched gateway; OldHTTP/1.0 no longer served",
             subject="host:edge-01", origin="tool", observed_at=1020)
    assert m.process_pending() == 1
    assert any(a["stale"] for a in m.artifacts(include_stale=True))

    # 4. Prune unreferenced noise older than t=950
    prune_report = m.prune_sources(before_observed_at=950)`,
    },
  ];

  const EPISTEMIC_RULES = [
    {
      kind: "hypothesis",
      status: "tentative",
      origins: "`user`, `tool`, `agent`, `persona`",
      quoteRule: "Must quote a real substring from a source; `text` may paraphrase the inference. Duplicate evidence entries are rejected.",
      timeRule: "Must be newer than the current note. Reopening `refuted -> tentative` requires an **unconsumed** `user`/`tool` source.",
    },
    {
      kind: "hypothesis",
      status: "refuted",
      origins: "`user` or `tool` only",
      quoteRule: "Must quote a real substring from a `user` or `tool` source.",
      timeRule: "Must be newer than the newest prior `user`/`tool` observation (not newer than agent speculation).",
    },
    {
      kind: "fact",
      status: "asserted",
      origins: "`user` or `tool` only",
      quoteRule: "`text` must **exactly equal** a supporting quote (from a new source during extraction).",
      timeRule: "Must be newer than the current note; note timestamp comes from the matching quote.",
    },
    {
      kind: "fact",
      status: "verified",
      origins: "`user`/`tool` + your `verification_policy`",
      quoteRule: "Only via `memory.verify()` on an `asserted` fact; blocked inside `process_pending()` and `revise()`.",
      timeRule: "Non-stale corroborating evidence + matching `expected_revision`.",
    },
    {
      kind: "fact",
      status: "refuted",
      origins: "`user` or `tool` only",
      quoteRule: "Must quote a real substring from a `user` or `tool` source. Can refute both `asserted` and `verified` facts.",
      timeRule: "Must be newer than the current note.",
    },
  ];

  const API_REFERENCE = [
    {
      method: "Memory(path, namespace, *, token_counter, completion=None, ...)",
      returns: "Memory",
      desc: "Opens or upgrades the SQLite DB (`v0 -> v5` with secondary indexes) and locks all reads/writes to `namespace`. Optional hooks & tuning: `verification_policy`, `summarizer`, `embedder`, `embedder_name`, `counter_name`, `busy_timeout_ms=5000`, `wal=False`.",
    },
    {
      method: "ingest(source_id, text, *, subject, origin, observed_at)",
      returns: "bool",
      desc: "Appends a raw log entry. Exact duplicate returns `False`; reusing an ID with different payload or colliding with pruned historical provenance raises `ValidationError`.",
    },
    {
      method: "process_pending(*, max_sources=32, overlap=4, max_current=32, max_chars=64000)",
      returns: "int",
      desc: "Reads a bounded batch, calls `completion()` outside any DB lock, validates quotes & timestamps, and commits revisions + stale flags + checkpoint atomically. Raises `SnapshotConflictError` on concurrent writes or `BudgetExceededError` if > `max_chars`.",
    },
    {
      method: "revise(change)",
      returns: "MemoryRecord",
      desc: "Applies an explicit quote-backed revision directly from your host code using `expected_revision` (`RevisionConflictError` on mismatch). Does not move `checkpoint`.",
    },
    {
      method: "verify(subject, key, *, expected_revision, evidence, verifier, reason='', verified_at=None)",
      returns: "MemoryRecord",
      desc: "Promotes an `asserted` fact to `verified` if your `verification_policy` approves (raises `VerificationRejectedError` if declined). Saves an audit entry under `record['verification']`.",
    },
    {
      method: "retrieve(query='', *, mode='lexical', semantic_weight=0.5, min_score=None)",
      returns: "list[MemoryRecord]",
      desc: "Returns only current conclusions in this namespace (never superseded versions). Supports `lexical` (searches `subject`, `key`, and `text` across history too), `semantic`, and `hybrid` modes.",
    },
    {
      method: "history(subject, key)",
      returns: "list[MemoryRecord]",
      desc: "Returns every revision in order, complete with original quotes, timestamps, verification metadata, and `superseded` flags.",
    },
    {
      method: "context(query='', *, budget=2000, include_artifacts=True, mode='lexical', ...)",
      returns: "ContextResult",
      desc: "Builds a prompt-ready string measured whole by `token_counter`. Packs records first, then query-relevant fresh summaries, and honestly reports `omitted`, `omitted_artifacts`, `stale_artifacts`, `unindexed_records`, `pending`, `degraded`, and `metadata_omitted`.",
    },
    {
      method: "summarize(subject=None, *, key=None, kind=None, max_records=32, max_chars=64000)",
      returns: "ArtifactRecord",
      desc: "Calls your `summarizer` outside DB locks to create a subject profile or namespace summary with exact `(subject, key, revision)` dependencies. Prevents cross-subject key overwrites.",
    },
    {
      method: "artifacts(*, subject=None, include_stale=False)",
      returns: "list[ArtifactRecord]",
      desc: "Lists derived summaries in this namespace (fresh only by default, or pass `include_stale=True` to see invalidated summaries and why they went stale).",
    },
    {
      method: "index_embeddings(*, max_records=64) / reindex_embeddings(*, drop_old_models=True) / embedding_status()",
      returns: "int / ReindexReport / EmbeddingStatus",
      desc: "Computes and stores vectors outside DB locks, skips concurrently superseded or erased-and-recreated records, enforces vector dimensions per model, and migrates cleanly between embedder versions.",
    },
    {
      method: "sources() / checkpoint / schema_version",
      returns: "list[SourceRecord] / int / int",
      desc: "Inspect raw journal entries in this namespace, the current processed sequence watermark, and the SQLite schema version (`5`).",
    },
    {
      method: "prune_sources(*, before_observed_at, keep_referenced=True)",
      returns: "PruneReport",
      desc: "Deletes old processed sources before the cutoff timestamp. Never touches pending sources, and keeps sources still cited by revisions by default.",
    },
    {
      method: "erase_subject(subject) / erase_namespace() / vacuum()",
      returns: "dict / None",
      desc: "Atomically hard-deletes a subject or entire namespace across all tables (marking dependent summaries stale), plus explicit SQLite `VACUUM`.",
    },
    {
      method: "AsyncMemory(path, namespace, *, token_counter, completion=None, ...)",
      returns: "AsyncMemory",
      desc: "Zero-dependency `asyncio` wrapper (`async with AsyncMemory(...) as mem:`). Runs SQLite on a dedicated single-thread executor and bridges both sync and `async def` callbacks.",
    },
    {
      method: "completion_response_schema() / summary_response_schema()",
      returns: "dict",
      desc: "Returns strict JSON Schema dictionaries ready for OpenAI, Anthropic, or Google Gemini structured outputs (`examples/adapters/` has drop-in recipes).",
    },
    {
      method: "Typed Exceptions & Protocols (citemem.*)",
      returns: "Classes / Protocols",
      desc: "Exports `CiteMemError`, `ConflictError`, `SnapshotConflictError`, `RevisionConflictError`, `ValidationError`, `VerificationRejectedError`, `BudgetExceededError`, plus PEP 561 `py.typed` and `CompletionFn` / `TokenCounterFn` / `EmbedderFn` protocols.",
    },
  ];

  Object.assign(window.CiteMemSite, {
    HERO_CODE,
    PIPELINE_STAGES,
    TUTORIALS,
    SAMPLES,
    EPISTEMIC_RULES,
    API_REFERENCE,
  });
})();
