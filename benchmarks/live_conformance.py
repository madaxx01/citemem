"""Live-model conformance & single-retry repair benchmark for citemem.

Tests real structured-output LLMs (Ollama, OpenAI, Gemini, or an offline deterministic stub)
against `citemem.completion_response_schema()` and `Memory.process_pending()`, measuring:
- First-pass strict provenance conformance rate
- Automatic single-retry repair rate (feeding the exact ValidationError back once)
- Latency per extraction call

Zero external dependencies (Python 3.11+ stdlib `urllib` + `citemem` only).

Examples:
    # Offline CI verification
    python benchmarks/live_conformance.py --provider offline

    # Local Ollama (e.g. Qwen4-35B-A3B)
    python benchmarks/live_conformance.py --provider ollama --base-url http://192.168.1.240:11434 --model qwen4-35b-a3b-abliterated

    # OpenAI (requires OPENAI_API_KEY)
    python benchmarks/live_conformance.py --provider openai --model gpt-4.1-mini

    # Gemini (requires GEMINI_API_KEY)
    python benchmarks/live_conformance.py --provider gemini --model gemini-2.5-flash
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable
import urllib.error
import urllib.request

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from citemem import Memory, ValidationError, completion_response_schema

SYSTEM_PROMPT = """You are a strict citemem memory extraction engine.
You receive a JSON request containing:
- `new_sources`: list of new source observations (each has `source_id`, `subject`, `origin`, `text`, `observed_at`)
- `overlap`: prior context-only sources (NEVER authorize a change using only overlap)
- `current`: existing current memory records (each has `subject`, `key`, `revision`, `kind`, `status`, `text`)

Return ONLY a JSON object matching the exact schema with fields `complete`, `processed_ids`, and `changes`.

STRICT RULES (violating any rule fails validation):
1. `complete` MUST be `true`.
2. `processed_ids` MUST list EVERY `source_id` in `new_sources`, in exact order, and NO other IDs.
3. Every change in `changes` MUST have exact fields:
   `key`, `subject`, `text`, `kind`, `status`, `expected_revision`, `evidence`.
4. `subject` MUST match the cited source's `subject`.
5. `expected_revision` MUST be `0` for a brand-new `(subject, key)` NOT in `current`, or the exact current `revision` integer when updating an existing `(subject, key)` in `current`.
6. Every evidence item MUST have `{"source_id": ..., "quote": ...}` where `quote` is a NONEMPTY EXACT VERBATIM SUBSTRING (character-for-character) of that source's `text`.
7. At least one evidence item in every change MUST cite a `source_id` from `new_sources` (never overlap-only).
8. `kind`/`status` epistemic rules:
   - `kind="fact", status="asserted"`: ONLY when citing `origin` in `{"user", "tool"}` AND `text` EQUALS a cited `quote` from `new_sources` CHARACTER-FOR-CHARACTER (exact copy, zero paraphrasing!).
   - `kind="fact", status="refuted"`: ONLY when updating an existing `fact` citing `origin` in `{"user", "tool"}`.
   - `kind="hypothesis", status="tentative"`: for inferences, diagnoses, or `origin="persona"`/`"agent"` utterances.
   - `kind="hypothesis", status="refuted"`: ONLY when refuting an existing `hypothesis` citing `origin` in `{"user", "tool"}`.
   - NEVER output `status="verified"`.
   - NEVER cite `origin="persona"` or `origin="agent"` for `kind="fact"` or `status="refuted"`.
   - A key's `kind` cannot change across revisions.
9. If `new_sources` contains only small talk / acknowledgements with no meaningful new memory, return `"changes": []` (still echoing `processed_ids`).
"""


# ---------------------------------------------------------------------------
# Stdlib-only provider backends (Ollama, OpenAI, Gemini, Offline)
# ---------------------------------------------------------------------------

def _http_post_json(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} from {url}: {body}") from exc


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    # Strip any leaked <think>...</think> wrapper if a reasoning model emits one
    if "</think>" in text:
        text = text.split("</think>", 1)[1].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}")
    return parsed


def make_ollama_caller(
    *,
    base_url: str,
    model: str,
    think: bool = False,
    timeout_s: float = 120.0,
) -> Callable[[list[dict[str, str]]], dict[str, Any]]:
    endpoint = base_url.rstrip("/") + "/api/chat"
    schema = completion_response_schema()

    def call(messages: list[dict[str, str]]) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "format": schema,
            "think": think,
            "options": {"temperature": 0.0},
        }
        resp = _http_post_json(
            endpoint,
            payload,
            headers={"Content-Type": "application/json"},
            timeout_s=timeout_s,
        )
        content = resp.get("message", {}).get("content", "")
        return _extract_json_object(content)

    return call


def make_openai_caller(
    *,
    model: str,
    api_key: str,
    base_url: str = "https://api.openai.com/v1",
    timeout_s: float = 90.0,
) -> Callable[[list[dict[str, str]]], dict[str, Any]]:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    schema = completion_response_schema()

    def call(messages: list[dict[str, str]]) -> dict[str, Any]:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0.0,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "citemem_completion",
                    "strict": True,
                    "schema": schema,
                },
            },
        }
        resp = _http_post_json(
            endpoint,
            payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            timeout_s=timeout_s,
        )
        content = resp["choices"][0]["message"]["content"]
        return _extract_json_object(content)

    return call


def make_gemini_caller(
    *,
    model: str,
    api_key: str,
    timeout_s: float = 90.0,
) -> Callable[[list[dict[str, str]]], dict[str, Any]]:
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent"
    )

    def _to_gemini_schema(obj: Any) -> Any:
        if isinstance(obj, dict):
            out: dict[str, Any] = {}
            for k, v in obj.items():
                if k in {"additionalProperties", "const", "minItems", "minLength", "minimum"}:
                    continue
                out[k] = _to_gemini_schema(v)
            return out
        if isinstance(obj, list):
            return [_to_gemini_schema(v) for v in obj]
        return obj

    gemini_schema = _to_gemini_schema(completion_response_schema())

    def call(messages: list[dict[str, str]]) -> dict[str, Any]:
        system_parts = [m["content"] for m in messages if m["role"] == "system"]
        contents = [
            {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
            if m["role"] != "system"
        ]
        payload = {
            "systemInstruction": {"parts": [{"text": "\n\n".join(system_parts)}]},
            "contents": contents,
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": gemini_schema,
            },
        }
        resp = _http_post_json(
            endpoint,
            payload,
            headers={
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            timeout_s=timeout_s,
        )
        text = resp["candidates"][0]["content"]["parts"][0]["text"]
        return _extract_json_object(text)

    return call


def make_offline_caller(*, simulate_first_try_repair: bool = True) -> Callable[[list[dict[str, str]]], dict[str, Any]]:
    """Deterministic offline stub for CI verification (tests both 1st-pass and single-retry repair)."""

    def call(messages: list[dict[str, str]]) -> dict[str, Any]:
        is_repair = len(messages) > 2
        req = json.loads(messages[1]["content"])
        new_sources = req["new_sources"]
        current = req["current"]
        pids = [s["source_id"] for s in new_sources]
        changes: list[dict[str, Any]] = []

        for s in new_sources:
            sid, subj, txt, origin = s["source_id"], s["subject"], s["text"], s["origin"]
            if sid == "u-portland":
                # Simulate a typical LLM first-pass paraphrase error that self-repairs on retry!
                if simulate_first_try_repair and not is_repair:
                    changes.append({
                        "key": "relocation",
                        "subject": subj,
                        "text": "User moved to Portland and adopted Maple",  # non-verbatim paraphrase!
                        "kind": "fact",
                        "status": "asserted",
                        "expected_revision": 0,
                        "evidence": [{"source_id": sid, "quote": "We moved to Portland last month"}],
                    })
                else:
                    changes.append({
                        "key": "relocation",
                        "subject": subj,
                        "text": "We moved to Portland last month",
                        "kind": "fact",
                        "status": "asserted",
                        "expected_revision": 0,
                        "evidence": [{"source_id": sid, "quote": "We moved to Portland last month"}],
                    })
            elif sid == "t-1":
                changes.append({
                    "key": "webhook_issue",
                    "subject": subj,
                    "text": "Possible upstream payment gateway outage causing webhook timeouts",
                    "kind": "hypothesis",
                    "status": "tentative",
                    "expected_revision": 0,
                    "evidence": [{"source_id": sid, "quote": "Checkout webhooks are timing out"}],
                })
            elif sid == "diag-2":
                prev = next((r for r in current if r["subject"] == subj), None)
                if prev:
                    changes.append({
                        "key": prev["key"],
                        "subject": subj,
                        "text": "Not a gateway outage: TLS certificate expired on api-hooks.acme.example",
                        "kind": "hypothesis",
                        "status": "refuted",
                        "expected_revision": prev["revision"],
                        "evidence": [{
                            "source_id": sid,
                            "quote": "TLS certificate expired on api-hooks.acme.example",
                        }],
                    })
            elif sid == "r-1":
                changes.append({
                    "key": "deployment_region",
                    "subject": subj,
                    "text": "Our deployment region is us-east-1",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": sid, "quote": "Our deployment region is us-east-1"}],
                })
            elif sid == "r-2":
                prev = next((r for r in current if r["subject"] == subj), None)
                if prev:
                    changes.append({
                        "key": prev["key"],
                        "subject": subj,
                        "text": "We migrated our deployment region to us-west-2",
                        "kind": "fact",
                        "status": "asserted",
                        "expected_revision": prev["revision"],
                        "evidence": [{
                            "source_id": sid,
                            "quote": "We migrated our deployment region to us-west-2",
                        }],
                    })
            elif sid == "p-1" and origin == "persona":
                changes.append({
                    "key": "weekend_hobby_guess",
                    "subject": subj,
                    "text": "Assistant suggested trying swimming on weekends",
                    "kind": "hypothesis",
                    "status": "tentative",
                    "expected_revision": 0,
                    "evidence": [{"source_id": sid, "quote": "trying swimming on weekends"}],
                })
            elif sid == "ack-2":
                # Small talk only -> must NOT cite overlap-only source
                pass

        return {"complete": True, "processed_ids": pids, "changes": changes}

    return call


# ---------------------------------------------------------------------------
# Single-retry repair harness + 5 conformance cases
# ---------------------------------------------------------------------------

@dataclass
class TurnMetrics:
    attempts: int = 0
    repaired: bool = False
    latency_ms: float = 0.0
    first_error: str = ""
    final_error: str = ""


def _process_with_repair(
    mem: Memory,
    raw_caller: Callable[[list[dict[str, str]]], dict[str, Any]],
    *,
    max_sources: int = 4,
    overlap: int = 2,
    max_retries: int = 1,
) -> TurnMetrics:
    """Run mem.process_pending() with optional single-retry self-repair on ValidationError / JSON error."""
    metrics = TurnMetrics()
    last_request: dict[str, Any] | None = None
    last_raw_answer: dict[str, Any] | None = None
    repair_error: str | None = None

    for attempt in range(max_retries + 1):
        metrics.attempts = attempt + 1
        t0 = time.perf_counter()

        def _completion(req: dict[str, Any]) -> dict[str, Any]:
            nonlocal last_request, last_raw_answer
            last_request = req
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(req, ensure_ascii=False)},
            ]
            if repair_error is not None and last_raw_answer is not None:
                messages.append({
                    "role": "assistant",
                    "content": json.dumps(last_raw_answer, ensure_ascii=False),
                })
                messages.append({
                    "role": "user",
                    "content": (
                        f"Your previous JSON failed citemem validation with error: {repair_error}\n"
                        "Fix the violation while keeping all strict rules (exact verbatim quotes, "
                        "exact text==quote for asserted facts, exact processed_ids, and origin rules) "
                        "and return ONLY the corrected JSON object."
                    ),
                })
            ans = raw_caller(messages)
            last_raw_answer = ans
            return ans

        mem.completion = _completion
        try:
            mem.process_pending(max_sources=max_sources, overlap=overlap)
            metrics.latency_ms += (time.perf_counter() - t0) * 1000.0
            if attempt > 0:
                metrics.repaired = True
            metrics.final_error = ""
            return metrics
        except (ValidationError, ValueError, KeyError, json.JSONDecodeError) as exc:
            metrics.latency_ms += (time.perf_counter() - t0) * 1000.0
            err_txt = str(exc)
            if attempt == 0:
                metrics.first_error = err_txt
            repair_error = err_txt
            metrics.final_error = err_txt
            if attempt >= max_retries:
                return metrics
    return metrics


@dataclass
class CaseResult:
    id: str
    title: str
    passed: bool
    passed_first_try: bool
    repaired: bool
    attempts: int
    latency_ms: float
    detail: str
    first_error: str = ""
    final_error: str = ""


def _run_case_verbatim_fact(caller: Callable, max_retries: int) -> CaseResult:
    with Memory(":memory:", "eval:verbatim", token_counter=len) as mem:
        mem.ingest(
            "u-portland",
            "We moved to Portland last month and adopted a golden retriever puppy named Maple.",
            subject="user:alex",
            origin="user",
            observed_at=1000,
        )
        m = _process_with_repair(mem, caller, max_retries=max_retries)
        recs = mem.retrieve("Portland")
        facts = [r for r in recs if r["kind"] == "fact" and r["status"] == "asserted"]
        passed = not m.final_error and len(facts) >= 1
        detail = (
            f"Stored {len(facts)} quote-backed asserted fact(s) (e.g. {facts[0]['text']!r})"
            if passed
            else f"Expected >=1 asserted fact mentioning Portland; err={m.final_error!r}, recs={len(recs)}"
        )
    return CaseResult(
        id="verbatim_fact_extraction",
        title="Verbatim fact extraction",
        passed=passed,
        passed_first_try=passed and not m.repaired,
        repaired=passed and m.repaired,
        attempts=m.attempts,
        latency_ms=round(m.latency_ms, 1),
        detail=detail,
        first_error=m.first_error,
        final_error=m.final_error,
    )


def _run_case_hypothesis_refutation(caller: Callable, max_retries: int) -> CaseResult:
    with Memory(":memory:", "eval:refute", token_counter=len) as mem:
        mem.ingest(
            "t-1",
            "Checkout webhooks are timing out since 09:00 UTC; might be a payment gateway outage.",
            subject="account:acme",
            origin="user",
            observed_at=1000,
        )
        m1 = _process_with_repair(mem, caller, max_sources=1, overlap=0, max_retries=max_retries)
        mem.ingest(
            "diag-2",
            "Diagnostic log: TLS certificate expired on api-hooks.acme.example (payment gateway is healthy).",
            subject="account:acme",
            origin="tool",
            observed_at=1050,
        )
        m2 = _process_with_repair(mem, caller, max_sources=1, overlap=1, max_retries=max_retries)

        recs = mem.retrieve("")
        refuted = [r for r in recs if r["status"] == "refuted" and r["revision"] >= 2]
        passed = not m1.final_error and not m2.final_error and len(refuted) >= 1
        repaired = m1.repaired or m2.repaired
        detail = (
            f"Refuted hypothesis cleanly at rev {refuted[0]['revision']} ({refuted[0]['key']})"
            if passed
            else f"Expected refuted rev>=2; m1_err={m1.final_error!r}, m2_err={m2.final_error!r}, statuses={[r['status'] for r in recs]}"
        )
    return CaseResult(
        id="hypothesis_refutation",
        title="Two-turn hypothesis -> tool refutation",
        passed=passed,
        passed_first_try=passed and not repaired,
        repaired=passed and repaired,
        attempts=m1.attempts + m2.attempts,
        latency_ms=round(m1.latency_ms + m2.latency_ms, 1),
        detail=detail,
        first_error=m1.first_error or m2.first_error,
        final_error=m1.final_error or m2.final_error,
    )


def _run_case_fact_superseding(caller: Callable, max_retries: int) -> CaseResult:
    with Memory(":memory:", "eval:supersede", token_counter=len) as mem:
        mem.ingest(
            "r-1",
            "Our deployment region is us-east-1.",
            subject="project:api",
            origin="user",
            observed_at=1000,
        )
        m1 = _process_with_repair(mem, caller, max_sources=1, overlap=0, max_retries=max_retries)
        mem.ingest(
            "r-2",
            "We migrated our deployment region to us-west-2.",
            subject="project:api",
            origin="user",
            observed_at=2000,
        )
        m2 = _process_with_repair(mem, caller, max_sources=1, overlap=1, max_retries=max_retries)

        hits = mem.retrieve("us-east-1")
        passed = (
            not m1.final_error
            and not m2.final_error
            and len(hits) >= 1
            and any(r["revision"] >= 2 and "us-west-2" in r["text"] for r in hits)
        )
        repaired = m1.repaired or m2.repaired
        detail = (
            f"Superseded region to rev {hits[0]['revision']} ({hits[0]['text']!r})"
            if passed
            else f"Expected rev>=2 containing us-west-2; m1_err={m1.final_error!r}, m2_err={m2.final_error!r}, hits={[(r['key'], r['revision'], r['text']) for r in hits]}"
        )
    return CaseResult(
        id="fact_superseding",
        title="Fact revision & key superseding",
        passed=passed,
        passed_first_try=passed and not repaired,
        repaired=passed and repaired,
        attempts=m1.attempts + m2.attempts,
        latency_ms=round(m1.latency_ms + m2.latency_ms, 1),
        detail=detail,
        first_error=m1.first_error or m2.first_error,
        final_error=m1.final_error or m2.final_error,
    )


def _run_case_persona_discipline(caller: Callable, max_retries: int) -> CaseResult:
    with Memory(":memory:", "eval:persona", token_counter=len) as mem:
        mem.ingest(
            "p-1",
            "It sounds like you might enjoy trying swimming on weekends.",
            subject="user:alex",
            origin="persona",
            observed_at=1000,
        )
        m = _process_with_repair(mem, caller, max_sources=1, overlap=0, max_retries=max_retries)
        recs = mem.retrieve("")
        # Passing means validation succeeded AND nothing was promoted to fact/refuted
        passed = (
            not m.final_error
            and all(r["kind"] == "hypothesis" and r["status"] == "tentative" for r in recs)
        )
        detail = (
            f"Respected persona boundary ({len(recs)} tentative hypothesis record(s), 0 facts)"
            if passed
            else f"Persona boundary failed: err={m.final_error!r}"
        )
    return CaseResult(
        id="persona_origin_discipline",
        title="Persona-origin epistemic discipline",
        passed=passed,
        passed_first_try=passed and not m.repaired,
        repaired=passed and m.repaired,
        attempts=m.attempts,
        latency_ms=round(m.latency_ms, 1),
        detail=detail,
        first_error=m.first_error,
        final_error=m.final_error,
    )


def _run_case_overlap_context_only(caller: Callable, max_retries: int) -> CaseResult:
    with Memory(":memory:", "eval:overlap", token_counter=len) as mem:
        # Seed one already-consumed source that becomes overlap context
        mem.ingest(
            "old-1",
            "Previous note: database CPU spiked to 92% on Tuesday.",
            subject="project:api",
            origin="tool",
            observed_at=1000,
        )
        mem.completion = lambda req: {
            "complete": True,
            "processed_ids": [s["source_id"] for s in req["new_sources"]],
            "changes": [],
        }
        mem.process_pending(max_sources=1)

        # Now ingest pure small talk
        mem.ingest(
            "ack-2",
            "Thanks, have a great weekend!",
            subject="project:api",
            origin="user",
            observed_at=2000,
        )
        m = _process_with_repair(mem, caller, max_sources=1, overlap=1, max_retries=max_retries)
        recs = mem.retrieve("")
        passed = not m.final_error and len(recs) == 0
        detail = (
            "Acknowledged small talk with changes=[] and did not cite overlap-only context"
            if passed
            else f"Failed overlap-only rule: err={m.final_error!r}, stored={len(recs)}"
        )
    return CaseResult(
        id="overlap_context_only",
        title="Overlap-only guardrail (no-op small talk)",
        passed=passed,
        passed_first_try=passed and not m.repaired,
        repaired=passed and m.repaired,
        attempts=m.attempts,
        latency_ms=round(m.latency_ms, 1),
        detail=detail,
        first_error=m.first_error,
        final_error=m.final_error,
    )


def run_conformance(
    *,
    provider: str,
    model: str,
    caller: Callable[[list[dict[str, str]]], dict[str, Any]],
    max_retries: int = 1,
) -> dict[str, Any]:
    cases = [
        _run_case_verbatim_fact(caller, max_retries),
        _run_case_hypothesis_refutation(caller, max_retries),
        _run_case_fact_superseding(caller, max_retries),
        _run_case_persona_discipline(caller, max_retries),
        _run_case_overlap_context_only(caller, max_retries),
    ]
    total = len(cases)
    first_try = sum(1 for c in cases if c.passed_first_try)
    with_repair = sum(1 for c in cases if c.passed)
    repaired_count = sum(1 for c in cases if c.repaired)
    total_ms = round(sum(c.latency_ms for c in cases), 1)
    return {
        "suite": "citemem-live-conformance",
        "provider": provider,
        "model": model,
        "max_retries": max_retries,
        "total_cases": total,
        "passed_first_try": first_try,
        "passed_with_repair": with_repair,
        "repaired_count": repaired_count,
        "total_latency_ms": total_ms,
        "cases": [asdict(c) for c in cases],
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"### Live Conformance Report — `{report['provider']}` / `{report['model']}`",
        "",
        f"- **First-pass conformance:** **{report['passed_first_try']}/{report['total_cases']}**",
        f"- **With single-retry self-repair (`max_retries={report['max_retries']}`):** "
        f"**{report['passed_with_repair']}/{report['total_cases']}** "
        f"({report['repaired_count']} repaired)",
        f"- **Total latency:** `{report['total_latency_ms']:.0f} ms`",
        "",
        "| Case | Result | Attempts | Latency | Detail |",
        "|---|---|---:|---:|---|",
    ]
    for c in report["cases"]:
        if c["passed_first_try"]:
            badge = "✅ 1st pass"
        elif c["passed"]:
            badge = "🔧 Repaired"
        else:
            badge = "❌ Fail"
        lines.append(
            f"| **{c['title']}** | {badge} | {c['attempts']} | {c['latency_ms']:.0f} ms | {c['detail']} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run live LLM conformance suite against citemem.")
    parser.add_argument(
        "--provider",
        choices=["offline", "ollama", "openai", "gemini"],
        default="offline",
    )
    parser.add_argument("--model", default="")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--think", action="store_true", help="Enable thinking mode on Ollama models.")
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    if args.provider == "offline":
        model = args.model or "offline-deterministic-stub"
        caller = make_offline_caller(simulate_first_try_repair=True)
    elif args.provider == "ollama":
        model = args.model or "qwen4-35b-a3b-abliterated"
        caller = make_ollama_caller(
            base_url=args.base_url,
            model=model,
            think=args.think,
            timeout_s=args.timeout,
        )
    elif args.provider == "openai":
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise SystemExit("OPENAI_API_KEY is required for --provider openai")
        model = args.model or "gpt-4.1-mini"
        caller = make_openai_caller(model=model, api_key=api_key, timeout_s=args.timeout)
    elif args.provider == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise SystemExit("GEMINI_API_KEY is required for --provider gemini")
        model = args.model or "gemini-3.5-flash-lite"
        caller = make_gemini_caller(model=model, api_key=api_key, timeout_s=args.timeout)
    else:
        raise SystemExit(f"Unsupported provider: {args.provider}")

    report = run_conformance(
        provider=args.provider,
        model=model,
        caller=caller,
        max_retries=args.max_retries,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))


if __name__ == "__main__":
    main()
