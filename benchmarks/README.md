# citemem Benchmarks & Live Conformance Suite

Zero-dependency evaluation scripts verifying `citemem`'s epistemic guarantees offline and testing real structured-output LLMs against `completion_response_schema()`.

## 1. Contradiction & Stale-Profile Benchmark (Offline)

Compares `citemem` against a transparent, deterministic `NaiveVectorSummaryMemory` baseline (flat vector RAG + cached subject summary without provenance or dependency tracking) across 6 real-world failure modes:

```bash
python benchmarks/contradiction_benchmark.py
python benchmarks/contradiction_benchmark.py --json
```

### Results

**Score:** `citemem` **6/6** vs. Naive Vector + Cached Summary **0/6**

| Scenario | citemem | Naive Vector + Summary |
|---|---|---|
| **Fact superseding (old term query)** | ✅ PASS — Query `'Seattle'` resolves to rev 2 (`'We just moved to Portland last month'`); rev 1 preserved as superseded in `history()` | ❌ FAIL — Top hit returns stale claim (`'We live in Seattle right near Green Lake.'`) |
| **Refutation → atomic profile invalidation** | ✅ PASS — Derived profile atomically marked `stale=True`, withheld from `context()`, `degraded=True` | ❌ FAIL — Cached profile still claims `'allergic to peanuts'` with `degraded=False` |
| **Hallucinated / non-verbatim quote rejection** | ✅ PASS — Blocked commit with `ValidationError`; 0 corrupted rows stored | ❌ FAIL — Persisted unverified fabrication permanently |
| **Persona / assistant speculation isolation** | ✅ PASS — Blocked `persona` → `fact` promotion with `ValidationError` | ❌ FAIL — Assistant speculation stored identically to user facts |
| **Verified fact protection & temporal monotonicity** | ✅ PASS — Blocked both `verified -> asserted` downgrade and older-timestamp refutation | ❌ FAIL — Unverified/stale claim returned alongside verified contract cap |
| **Strict prompt budget & explicit degradation** | ✅ PASS — Exact fit `340/340` chars, `omitted=12`, `degraded=True` | ❌ FAIL — Silently truncated mid-text with `degraded=False` |

---

## 2. Live-Model Conformance & Single-Retry Repair Runner

Evaluates real LLMs (Ollama, OpenAI, Gemini, or an offline CI stub) against `completion_response_schema()` and `Memory.process_pending()` across 5 extraction tasks:

1. **Verbatim fact extraction** (`text == quote` exact substring match)
2. **Two-turn hypothesis → tool refutation** (`tentative` → `refuted` at `revision=2`)
3. **Fact revision & key superseding** (updating an existing `(subject, key)` cleanly)
4. **Persona-origin epistemic discipline** (never promoting `origin="persona"` to `fact` or `refuted`)
5. **Overlap-only guardrail** (acknowledging small talk with `changes=[]` without citing overlap-only context)

When a model raises `ValidationError` on attempt 1, the runner feeds the exact error back once (`--max-retries 1`) to measure single-retry self-repair rates.

### Run it yourself

```bash
# Offline deterministic CI check (no network or API keys)
python benchmarks/live_conformance.py --provider offline

# Local Ollama model (e.g. Qwen4-35B-A3B or Gemma 4)
python benchmarks/live_conformance.py \
  --provider ollama \
  --base-url http://127.0.0.1:11434 \
  --model qwen4-35b-a3b-abliterated

# OpenAI (requires OPENAI_API_KEY)
python benchmarks/live_conformance.py --provider openai --model gpt-4.1-mini

# Google Gemini (requires GEMINI_API_KEY)
python benchmarks/live_conformance.py --provider gemini --model gemini-3.5-flash-lite
```

### Reference Live Runs (2026-12-13)

| Provider / Model | Hardware / Runtime | 1st-Pass | With 1-Retry Repair | Total Latency (7 calls) | Notes |
|---|---|---:|---:|---:|---|
| **Google `gemini-3.5-flash-lite`** | Gemini API (`v1beta`) | **5/5** | **5/5** | `6.3 s` | All 5 tasks passed on first attempt |
| **Ollama `qwen4-35b-a3b-abliterated`** | Local RTX 3060 (12 GB) + 23 GiB RAM, 64K `q8_0` | **5/5** | **5/5** | `20.8 s` | Local 35B MoE matched cloud accuracy & beat `gpt-4.1-mini` latency |
| **OpenAI `gpt-4.1-mini`** | OpenAI Chat Completions (`strict: true`) | **5/5** | **5/5** | `22.1 s` | All 5 tasks passed on first attempt |
| **Ollama `gemma4:12b-it-qat`** | Local RTX 3060 (12 GB) | **4/5** | **4/5** | `17.7 s` *(warm)* | Zero validation errors; skipped creating hypothesis on 2-turn refutation |
