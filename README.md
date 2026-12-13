# citemem

[![PyPI version](https://img.shields.io/pypi/v/citemem.svg)](https://pypi.org/project/citemem/)
[![Python versions](https://img.shields.io/pypi/pyversions/citemem.svg)](https://pypi.org/project/citemem/)
[![CI](https://github.com/madaxx01/citemem/actions/workflows/ci.yml/badge.svg)](https://github.com/madaxx01/citemem/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)

**citemem** is a zero-dependency SQLite memory library for AI agents where every memory must be backed by an exact quote from a logged source, so you can always trace why your agent believes something.

- **Zero runtime dependencies** — Python ≥ 3.11 and stdlib `sqlite3` only. Bring your own LLM, embedder, and token counter.
- **Verbatim provenance & history** — every note cites an exact substring from an immutable journal; overturned guesses stay in append-only `history()` while `retrieve()` returns only the current truth.
- **Honest prompt budgets** — `context(budget=...)` measures the entire rendered output with your token counter and explicitly flags `degraded=True` when sources are pending, records are omitted, summaries are stale, or semantic vectors are unindexed.
- **Strict isolation & lifecycle** — per-`namespace` scoping inside one SQLite file, host-gated `verify()` policies, auto-invalidating summaries, `AsyncMemory`, and GDPR `erase_subject()` / `erase_namespace()`.

**Try the live interactive demos (runs 100% offline in your browser):**
- [Sales Desk Walkthrough](https://madaxx01.github.io/citemem/) — see quote-backed account briefings update with full revision trails
- [Developer Playground & Playbooks](https://madaxx01.github.io/citemem/developers.html) — step through Support, SRE, and Sales scenarios, slide context budgets, and test fail-closed guardrails
- **[MayaKeeps (Flagship App)](https://github.com/madaxx01/mayakeeps)** — full local-first AI journaling companion, OpenAI Realtime voice partner, and illustrated scrapbook built on `citemem`

---

## Install

```bash
pip install citemem
```

Or with `uv`:

```bash
uv add citemem
```

For local development:

```bash
git clone https://github.com/madaxx01/citemem.git
cd citemem
uv sync
uv run pytest -q
```

---

## Use Directly in Claude Desktop, Cursor & Antigravity (`citemem-mcp`)

`citemem` ships a **zero-dependency MCP stdio server** (`citemem-mcp`) in the box — no extra packages, no Docker, no vector DB:

```json
{
  "mcpServers": {
    "citemem": {
      "command": "uvx",
      "args": ["--from", "citemem", "citemem-mcp", "--db", "~/.citemem/memory.db", "--namespace", "default"]
    }
  }
}
```

Exposes 10 quote-backed memory tools (`citemem_remember`, `citemem_ingest`, `citemem_revise`, `citemem_verify`, `citemem_retrieve`, `citemem_history`, `citemem_context`, `citemem_artifacts`, `citemem_status`, `citemem_erase_subject`), plus `--read-only` mode. See [`docs/mcp.md`](docs/mcp.md) for full details.

---

## Runnable Quickstart (No API Keys Needed)

Copy and run this self-contained example — it ingests a user ticket, records a cautious `tentative` hypothesis, overturns it when a diagnostic tool log arrives, and builds a budget-checked prompt context:

```python
from citemem import Memory

TICKET = "Customer reports checkout webhook timeouts since 09:00 UTC"
DIAG_LOG = "webhook-worker error: TLS certificate expired on api-hooks.acme.example"

# Deterministic offline stand-in for your LLM (see examples/adapters/ for OpenAI, Anthropic & Gemini)
def offline_extractor(request):
    changes = []
    for src in request["new_sources"]:
        if src["source_id"] == "ticket-101":
            changes.append({
                "key": "checkout-root-cause",
                "subject": "account:acme",
                "text": "Possible payment gateway outage causing webhook timeouts",
                "kind": "hypothesis",
                "status": "tentative",
                "expected_revision": 0,
                "evidence": [{"source_id": "ticket-101", "quote": TICKET}],
            })
        elif src["source_id"] == "diag-102":
            prev = next(r for r in request["current"] if r["key"] == "checkout-root-cause")
            changes.append({
                "key": "checkout-root-cause",
                "subject": "account:acme",
                "text": "Not a gateway outage: worker logs show an expired webhook TLS certificate",
                "kind": "hypothesis",
                "status": "refuted",
                "expected_revision": prev["revision"],
                "evidence": [{"source_id": "diag-102", "quote": DIAG_LOG}],
            })
    return {
        "complete": True,
        "processed_ids": [s["source_id"] for s in request["new_sources"]],
        "changes": changes,
    }

with Memory(":memory:", "tenant:acme", completion=offline_extractor, token_counter=len) as mem:
    mem.ingest("ticket-101", TICKET, subject="account:acme", origin="user", observed_at=1000)
    mem.process_pending(max_sources=1)
    print("Before log:", mem.retrieve("gateway")[0]["status"])

    mem.ingest("diag-102", DIAG_LOG, subject="account:acme", origin="tool", observed_at=1020)
    mem.process_pending(max_sources=1, overlap=1)

    # Searching the old guess ("gateway") returns the updated refuted conclusion:
    current = mem.retrieve("gateway")[0]
    history = mem.history("account:acme", "checkout-root-cause")
    ctx = mem.context("gateway", budget=2000)

    print("After log: ", current["status"], "|", current["text"])
    print("Revisions: ", [(r["revision"], r["status"], r["superseded"]) for r in history])
    print("Context:   ", ctx["count"], "chars | degraded =", ctx["degraded"])
```

Output:

```text
Before log: tentative
After log:  refuted | Not a gateway outage: worker logs show an expired webhook TLS certificate
Revisions:  [(1, 'tentative', True), (2, 'refuted', False)]
Context:    767 chars | degraded = False
```

---

## Why citemem Is Different

Most agent memory libraries (Mem0, Letta/MemGPT, Zep, or plain vector RAG) optimize for convenience by bundling hidden LLM calls, vector databases, and automatic rewriting. That works for casual chat, but makes it hard to audit *why* an agent believes a stale or hallucinated claim.

| Capability | citemem | Typical Managed / Vector Memory (Mem0, Zep, Letta, RAG) |
|---|---|---|
| **Runtime dependencies** | None (Python ≥3.11 + SQLite stdlib) | Vector DBs, graph stores, provider SDKs, or cloud services |
| **Hidden LLM calls / threads** | None — host-injected callables outside DB locks | Background extractors / summarizers / SDK clients |
| **Quote provenance** | Mandatory verbatim substring quote on every note | Optional or best-effort summaries |
| **Guesses vs. facts vs. verified** | Enforced (`hypothesis` vs `fact`; `verify()` requires host policy) | Usually flat memory strings |
| **Stale summary detection** | Atomic `stale=True` invalidation in the same SQLite commit | Manual or eventual refresh |
| **Budget honesty** | Exact counter over full rendered text + explicit `degraded` flags | Top-k chunk truncation |

---

## Connecting Real LLMs & Asyncio

- **Built-in JSON Schemas & Self-Repair Helpers:** `completion_response_schema()` and `summary_response_schema()` return strict JSON Schema dicts ready for structured outputs. Wrap any extractor with `with_repair(...)` / `with_async_repair(...)` to automatically feed `ValidationError` feedback back to smaller or local LLMs for bounded self-repair, and use `refresh_stale_artifacts(...)` to rebuild `stale=True` derived profiles in one call.
- **Copy-Paste Provider Adapters:** Zero-core-dependency adapters live in [`examples/adapters/`](examples/adapters/):
  - [`ollama_adapter.py`](examples/adapters/ollama_adapter.py) (Zero-dependency local/LAN Ollama `/api/chat` + `with_repair`)
  - [`openai_adapter.py`](examples/adapters/openai_adapter.py) (OpenAI Responses API structured outputs)
  - [`anthropic_adapter.py`](examples/adapters/anthropic_adapter.py) (Anthropic Messages forced tool use)
  - [`gemini_adapter.py`](examples/adapters/gemini_adapter.py) (Google GenAI JSON schema output)
  - [`tiktoken_counter.py`](examples/adapters/tiktoken_counter.py) (`tiktoken` exact token counting)
- **Fast Lexical Retrieval (`schema v6`):** Auto-detects SQLite FTS5 `trigram` support (`mem.fts5_enabled`) to prefilter lexical searches (~32× faster on 2,000 revisions) while preserving 100% exact substring parity and falling back transparently if FTS5 is unavailable.
- **Asyncio (`AsyncMemory`):** `async with AsyncMemory("app.sqlite3", "tenant:acme", ...) as mem:` safely serializes SQLite on a dedicated single-thread executor while dispatching `async def` model/embedder/policy callbacks back onto your running event loop.

---

## Runnable Examples

Run any of these offline examples directly from a clone:

```bash
python examples/support_agent_memory.py       # Multi-tenant support bot, verify(), summaries, GDPR erase
python examples/incident_response_playbook.py # SRE triage, direct revise(), shift-handoff budget
python examples/sales_desk_memory.py          # Python companion to the interactive Sales Desk demo
python examples/full_lifecycle_demo.py        # Schema v0->v5 migration, embeddings, pruning & erasure
```

---

## Benchmarks & Live Model Conformance

Reproducible, zero-dependency benchmarks live in [`benchmarks/`](benchmarks/README.md):

- **Contradiction & Stale-Profile Benchmark (`python benchmarks/contradiction_benchmark.py`):** Offline comparison of `citemem` vs. a flat vector RAG + cached summary baseline across 6 failure modes (fact superseding, refutation → atomic profile invalidation, hallucinated quote rejection, persona speculation isolation, verified-fact protection, and budget honesty): **`citemem` 6/6 vs. naive baseline 0/6**.
- **Live-Model Conformance Runner (`python benchmarks/live_conformance.py`):** Tests real OpenAI, Gemini, and local Ollama models against `completion_response_schema()` and `Memory.process_pending()`, measuring first-pass compliance and automatic single-retry repair rates:

| Model | Runtime | 1st-Pass | With 1-Retry Repair | Total Latency |
|---|---|---:|---:|---:|
| **`gemini-3.5-flash-lite`** | Gemini API | **5/5** | **5/5** | `6.3 s` |
| **`qwen4-35b-a3b-abliterated`** | Local Ollama (RTX 3060, 64K `q8_0`) | **5/5** | **5/5** | `20.8 s` |
| **`gpt-4.1-mini`** | OpenAI API (`strict: true`) | **5/5** | **5/5** | `22.1 s` |
| **`gemma4:12b-it-qat`** | Local Ollama (RTX 3060) | **4/5** | **4/5** | `17.7 s` *(warm)* |

See [`benchmarks/README.md`](benchmarks/README.md) for full scenario details and copy-paste commands to benchmark your own model.

---

## Flagship Showcase: MayaKeeps

Want to see **citemem** powering a full local-first AI application end to end?

**[MayaKeeps](https://github.com/madaxx01/mayakeeps)** is an open-source personal AI journaling companion, OpenAI Realtime voice partner, and illustrated keepsake scrapbook built directly on `citemem`:

<p align="center">
  <a href="https://github.com/madaxx01/mayakeeps">
    <img src="https://raw.githubusercontent.com/madaxx01/mayakeeps/main/docs/media/citemem-inspector.png" alt="MayaKeeps CiteMem Memory Inspector" width="88%" />
  </a>
</p>

What MayaKeeps demonstrates with `citemem`:
- **Quote-backed user facts & persona state:** Verbatim user facts (`subject="friend"`, `origin="user"`, `kind="fact"`, `status="asserted"`) alongside Maya's inner-life state (`subject="maya"`, `origin="persona"`, `kind="hypothesis"`, `status="tentative"`).
- **Interactive Memory Inspector UI:** Inspect cited source quotes, expand full `history()` timelines, promote memories via a custom `verify()` policy, and refute/forget claims with `revise()`.
- **Live derived-profile invalidation:** Verifying or refuting any memory immediately flips derived `subject_profile` artifacts to `STALE` in the UI until rebuilt via `summarize()`.
- **Zero-config lexical → hybrid upgrade:** Runs out of the box with lexical retrieval (ChatGPT subscription only) and upgrades automatically to OpenAI hybrid retrieval (`text-embedding-3-small`) when `OPENAI_API_KEY` is present.

---

## Documentation & Project Links

- **[SPEC.md](SPEC.md)** — full epistemic rules, dictionary contract, transaction lifecycle, and schema reference
- **[ROADMAP.md](ROADMAP.md)** — planned FTS5 trigram prefiltering, pluggable ANN backends, and live-model evals
- **[CHANGELOG.md](CHANGELOG.md)** — version history
- **[CONTRIBUTING.md](CONTRIBUTING.md)** & **[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)** — contribution setup and community standards
- **[SECURITY.md](SECURITY.md)** — security model and private vulnerability reporting

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
