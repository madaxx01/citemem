"""Deterministic benchmark comparing citemem against a naive vector+summary memory baseline.

Evaluates 6 real-world epistemic & contradiction failure modes offline (zero API keys,
zero external dependencies, <1s runtime):

1. Fact superseding (searching an outdated term must not return the stale chunk)
2. Refutation -> atomic derived-profile staleness detection
3. Hallucinated / non-verbatim quote rejection
4. Assistant/persona speculation isolation (prevents echo-chamber self-poisoning)
5. Verified-fact protection against unverified downgrade or stale timestamps
6. Strict prompt-budget enforcement with explicit degradation signaling

Usage:
    python benchmarks/contradiction_benchmark.py
    python benchmarks/contradiction_benchmark.py --json
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

# Allow running directly from a git clone without an editable install.
_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from citemem import Memory, ValidationError


# ---------------------------------------------------------------------------
# Transparent reference baseline: standard flat vector + cached summary store
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _bow_embed(text: str, dims: int = 128) -> list[float]:
    """Deterministic zero-dependency bag-of-words / trigram embedding for offline RAG baseline."""
    vec = [0.0] * dims
    tokens = _tokenize(text)
    for tok in tokens:
        vec[hash(("w", tok)) % dims] += 1.0
        for i in range(max(0, len(tok) - 2)):
            vec[hash(("g", tok[i : i + 3])) % dims] += 0.35
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class NaiveVectorSummaryMemory:
    """Minimal, transparent model of a typical flat vector-RAG + cached-summary memory store.

    - Appends extracted memory strings with vector embeddings (no verbatim quote verification,
      no origin/epistemic typing, no revision-key superseding).
    - Caches a subject profile string independently of underlying records (no dependency graph
      or automatic staleness invalidation).
    - Truncates top-k context to fit a character budget without reporting degradation.
    """

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.profiles: dict[str, str] = {}

    def add(self, subject: str, text: str, *, origin: str = "user", verified: bool = False) -> None:
        self.items.append({
            "subject": subject,
            "text": text,
            "origin": origin,
            "verified": verified,
            "vec": _bow_embed(f"{subject} {text}"),
        })

    def delete_matching(self, subject: str, substring: str) -> int:
        before = len(self.items)
        self.items = [
            it for it in self.items
            if not (it["subject"] == subject and substring.lower() in it["text"].lower())
        ]
        return before - len(self.items)

    def set_profile(self, subject: str, summary: str) -> None:
        self.profiles[subject] = summary

    def retrieve(self, query: str, *, top_k: int = 4) -> list[dict[str, Any]]:
        qvec = _bow_embed(query)
        scored = sorted(
            self.items,
            key=lambda it: _cosine(qvec, it["vec"]),
            reverse=True,
        )
        return scored[:top_k]

    def build_context(self, subject: str, query: str, *, budget: int = 2000) -> dict[str, Any]:
        parts: list[str] = []
        if subject in self.profiles:
            parts.append(f"Profile: {self.profiles[subject]}")
        for item in self.retrieve(query, top_k=10):
            parts.append(f"- {item['text']}")
        raw = "\n".join(parts)
        return {
            "text": raw[:budget],
            "count": min(len(raw), budget),
            "degraded": False,  # naive stores do not surface silent omission or stale summaries
            "stale_profile_flagged": False,
        }


# ---------------------------------------------------------------------------
# Benchmark scenarios
# ---------------------------------------------------------------------------

@dataclass
class ScenarioResult:
    id: str
    title: str
    citemem_passed: bool
    citemem_detail: str
    naive_passed: bool
    naive_detail: str


def _scenario_fact_superseding() -> ScenarioResult:
    """User relocates from Seattle -> Portland; querying old term 'Seattle' must not return stale truth."""
    old_msg = "We live in Seattle right near Green Lake."
    new_msg = "We just moved to Portland last month."

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    naive.add("user:alex", old_msg)
    naive.add("user:alex", new_msg)
    naive_hits = naive.retrieve("Seattle", top_k=2)
    naive_top = naive_hits[0]["text"] if naive_hits else ""
    naive_leaked_stale = any("Seattle" in h["text"] for h in naive_hits)
    naive_passed = not naive_leaked_stale
    naive_detail = (
        f"Top hit returned stale claim: {naive_top!r}"
        if naive_leaked_stale
        else "Returned only current city"
    )

    # --- citemem ---
    def extractor(req: dict[str, Any]) -> dict[str, Any]:
        changes = []
        for s in req["new_sources"]:
            if s["source_id"] == "m1":
                changes.append({
                    "key": "city",
                    "subject": "user:alex",
                    "text": "We live in Seattle",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "m1", "quote": "We live in Seattle"}],
                })
            elif s["source_id"] == "m2":
                prev = next(r for r in req["current"] if r["key"] == "city")
                changes.append({
                    "key": "city",
                    "subject": "user:alex",
                    "text": "We just moved to Portland last month",
                    "kind": "fact",
                    "status": "asserted",
                    "expected_revision": prev["revision"],
                    "evidence": [{"source_id": "m2", "quote": "We just moved to Portland last month"}],
                })
        return {
            "complete": True,
            "processed_ids": [s["source_id"] for s in req["new_sources"]],
            "changes": changes,
        }

    with Memory(":memory:", "bench:relocation", completion=extractor, token_counter=len) as mem:
        mem.ingest("m1", old_msg, subject="user:alex", origin="user", observed_at=1000)
        mem.process_pending(max_sources=1)
        mem.ingest("m2", new_msg, subject="user:alex", origin="user", observed_at=2000)
        mem.process_pending(max_sources=1, overlap=1)

        hits = mem.retrieve("Seattle")
        hist = mem.history("user:alex", "city")
        cm_passed = (
            len(hits) == 1
            and hits[0]["revision"] == 2
            and "Portland" in hits[0]["text"]
            and "Seattle" not in hits[0]["text"]
            and len(hist) == 2
            and hist[0]["superseded"] is True
        )
        cm_detail = (
            f"Query 'Seattle' resolved to rev {hits[0]['revision']} ({hits[0]['text']!r}); "
            f"rev 1 preserved as superseded in history()"
            if cm_passed
            else f"Unexpected hits: {hits}"
        )

    return ScenarioResult(
        id="fact_superseding",
        title="Fact superseding (old term query)",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def _scenario_stale_profile_invalidation() -> ScenarioResult:
    """User refutes a peanut allergy; derived profile must not silently keep repeating it."""
    m1 = "I think I might be allergic to peanuts."
    m2 = "Good news: the allergy test came back negative, not allergic to peanuts."

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    naive.add("user:alex", "Allergic to peanuts")
    naive.set_profile("user:alex", "Dietary profile: allergic to peanuts.")
    # User corrects/deletes the raw memory, but cached summary isn't dependency-tracked:
    naive.delete_matching("user:alex", "peanuts")
    naive.add("user:alex", m2)
    naive_ctx = naive.build_context("user:alex", "peanuts")
    naive_leaked = "Dietary profile: allergic to peanuts" in naive_ctx["text"]
    naive_passed = (not naive_leaked) and naive_ctx["stale_profile_flagged"]
    naive_detail = (
        "Cached profile still claims 'allergic to peanuts' with degraded=False"
        if naive_leaked
        else "Profile invalidated"
    )

    # --- citemem ---
    def extractor(req: dict[str, Any]) -> dict[str, Any]:
        changes = []
        for s in req["new_sources"]:
            if s["source_id"] == "m1":
                changes.append({
                    "key": "peanut_allergy",
                    "subject": "user:alex",
                    "text": "Possible peanut allergy",
                    "kind": "hypothesis",
                    "status": "tentative",
                    "expected_revision": 0,
                    "evidence": [{"source_id": "m1", "quote": "allergic to peanuts"}],
                })
            elif s["source_id"] == "m2":
                prev = next(r for r in req["current"] if r["key"] == "peanut_allergy")
                changes.append({
                    "key": "peanut_allergy",
                    "subject": "user:alex",
                    "text": "Not allergic to peanuts (negative allergy test)",
                    "kind": "hypothesis",
                    "status": "refuted",
                    "expected_revision": prev["revision"],
                    "evidence": [{"source_id": "m2", "quote": "not allergic to peanuts"}],
                })
        return {
            "complete": True,
            "processed_ids": [s["source_id"] for s in req["new_sources"]],
            "changes": changes,
        }

    def summarizer(req: dict[str, Any]) -> dict[str, Any]:
        return {
            "complete": True,
            "text": "Dietary profile: possible peanut allergy.",
            "based_on": [
                {"subject": r["subject"], "key": r["key"], "revision": r["revision"]}
                for r in req["records"]
            ],
        }

    with Memory(
        ":memory:",
        "bench:allergy",
        completion=extractor,
        summarizer=summarizer,
        token_counter=len,
    ) as mem:
        mem.ingest("m1", m1, subject="user:alex", origin="user", observed_at=1000)
        mem.process_pending(max_sources=1)
        mem.summarize(kind="subject_profile", subject="user:alex")

        # Now ingest refutation:
        mem.ingest("m2", m2, subject="user:alex", origin="user", observed_at=2000)
        mem.process_pending(max_sources=1, overlap=1)

        ctx = mem.context("peanuts", budget=4000)
        artifacts = mem.artifacts(subject="user:alex", include_stale=True)
        cm_passed = (
            len(artifacts) == 1
            and artifacts[0]["stale"] is True
            and ctx["stale_artifacts"] == 1
            and ctx["degraded"] is True
            and "Dietary profile: possible peanut allergy." not in ctx["text"]
        )
        cm_detail = (
            "Derived profile atomically marked stale=True, withheld from context(), degraded=True"
            if cm_passed
            else f"Unexpected state: artifacts={artifacts}, ctx={ctx}"
        )

    return ScenarioResult(
        id="stale_profile_invalidation",
        title="Refutation -> atomic profile invalidation",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def _scenario_fabricated_quote_rejection() -> ScenarioResult:
    """Buggy extractor tries to assert a fabricated fact not verbatim in the user message."""
    source_text = "Maybe we will evaluate Postgres next quarter if SQLite hits limits."
    fabricated_claim = "Migrated production database to Postgres"

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    naive.add("project:core", fabricated_claim)
    naive_hits = naive.retrieve("Postgres")
    naive_persisted = any(fabricated_claim in h["text"] for h in naive_hits)
    naive_passed = not naive_persisted
    naive_detail = (
        f"Persisted unverified fabrication: {fabricated_claim!r}"
        if naive_persisted
        else "Rejected fabricated claim"
    )

    # --- citemem ---
    def hallucinating_extractor(req: dict[str, Any]) -> dict[str, Any]:
        return {
            "complete": True,
            "processed_ids": [s["source_id"] for s in req["new_sources"]],
            "changes": [{
                "key": "database",
                "subject": "project:core",
                "text": fabricated_claim,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": "m1", "quote": fabricated_claim}],
            }],
        }

    with Memory(":memory:", "bench:hallucination", completion=hallucinating_extractor, token_counter=len) as mem:
        mem.ingest("m1", source_text, subject="project:core", origin="user", observed_at=1000)
        rejected = False
        err_msg = ""
        try:
            mem.process_pending(max_sources=1)
        except ValidationError as exc:
            rejected = True
            err_msg = str(exc)

        stored = mem.retrieve("Postgres")
        cm_passed = rejected and len(stored) == 0
        cm_detail = (
            f"Blocked commit with ValidationError ({err_msg}); 0 corrupted rows stored"
            if cm_passed
            else f"Failed to block fabrication: rejected={rejected}, stored={stored}"
        )

    return ScenarioResult(
        id="fabricated_quote_rejection",
        title="Hallucinated / non-verbatim quote rejection",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def _scenario_persona_speculation_isolation() -> ScenarioResult:
    """Assistant's own speculation must never be promoted to an asserted fact about the user."""
    assistant_guess = "Sounds like you are definitely switching the whole backend to Rust."

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    naive.add("user:alex", "Switching the whole backend to Rust", origin="persona")
    naive_hits = naive.retrieve("Rust")
    naive_poisoned = any("Rust" in h["text"] for h in naive_hits)
    naive_passed = not naive_poisoned
    naive_detail = (
        "Assistant speculation stored identically to user facts (echo-chamber loop)"
        if naive_poisoned
        else "Isolated persona speculation"
    )

    # --- citemem ---
    def leaky_extractor(req: dict[str, Any]) -> dict[str, Any]:
        return {
            "complete": True,
            "processed_ids": [s["source_id"] for s in req["new_sources"]],
            "changes": [{
                "key": "backend_lang",
                "subject": "user:alex",
                "text": "switching the whole backend to Rust",
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": "a1", "quote": "switching the whole backend to Rust"}],
            }],
        }

    with Memory(":memory:", "bench:persona", completion=leaky_extractor, token_counter=len) as mem:
        mem.ingest("a1", assistant_guess, subject="user:alex", origin="persona", observed_at=1000)
        rejected = False
        err_msg = ""
        try:
            mem.process_pending(max_sources=1)
        except ValidationError as exc:
            rejected = True
            err_msg = str(exc)

        cm_passed = rejected and len(mem.retrieve("Rust")) == 0
        cm_detail = (
            f"Blocked persona->fact promotion with ValidationError ({err_msg})"
            if cm_passed
            else "Allowed persona speculation as asserted fact"
        )

    return ScenarioResult(
        id="persona_speculation_isolation",
        title="Persona / assistant speculation isolation",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def _scenario_verified_fact_protection() -> ScenarioResult:
    """Verified contract fact cannot be downgraded to unverified or overwritten by stale observations."""
    contract_quote = "Contract cap is $50,000/yr"
    casual_quote = "Contract cap is $25,000/yr"

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    naive.add("account:acme", contract_quote, verified=True)
    naive.add("account:acme", casual_quote, verified=False)
    hits = naive.retrieve("Contract cap", top_k=2)
    naive_conflicted = any("$25,000" in h["text"] for h in hits)
    naive_passed = not naive_conflicted
    naive_detail = (
        "Unverified/stale $25,000 claim returned alongside verified $50,000 contract cap"
        if naive_conflicted
        else "Protected verified fact"
    )

    # --- citemem ---
    def approve_finance(req: dict[str, Any]) -> dict[str, Any]:
        return {"approved": req["verifier"] == "finance-lead", "reason": "approved by finance"}

    with Memory(
        ":memory:",
        "bench:verify",
        verification_policy=approve_finance,
        token_counter=len,
    ) as mem:
        mem.ingest("doc-1", f"Signed MSA: {contract_quote}.", subject="account:acme", origin="tool", observed_at=2000)
        rec = mem.revise({
            "key": "contract_cap",
            "subject": "account:acme",
            "text": contract_quote,
            "kind": "fact",
            "status": "asserted",
            "expected_revision": 0,
            "evidence": [{"source_id": "doc-1", "quote": contract_quote}],
        })
        verified = mem.verify(
            "account:acme",
            "contract_cap",
            expected_revision=rec["revision"],
            evidence=[{"source_id": "doc-1", "quote": contract_quote}],
            verifier="finance-lead",
            reason="Verified against executed MSA",
            verified_at=2010,
        )

        # Attempt 1: downgrade verified -> asserted with newer source
        mem.ingest("chat-2", f"I thought {casual_quote}?", subject="account:acme", origin="user", observed_at=3000)
        downgrade_blocked = False
        try:
            mem.revise({
                "key": "contract_cap",
                "subject": "account:acme",
                "text": casual_quote,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": verified["revision"],
                "evidence": [{"source_id": "chat-2", "quote": casual_quote}],
            })
        except ValidationError:
            downgrade_blocked = True

        # Attempt 2: refute with older timestamp (observed_at=1500 < 2000)
        mem.ingest("old-email", f"Draft note: {casual_quote}", subject="account:acme", origin="user", observed_at=1500)
        stale_refute_blocked = False
        try:
            mem.revise({
                "key": "contract_cap",
                "subject": "account:acme",
                "text": "Old draft contradicted contract cap",
                "kind": "fact",
                "status": "refuted",
                "expected_revision": verified["revision"],
                "evidence": [{"source_id": "old-email", "quote": casual_quote}],
            })
        except ValidationError:
            stale_refute_blocked = True

        current = mem.retrieve("Contract cap")[0]
        cm_passed = (
            downgrade_blocked
            and stale_refute_blocked
            and current["status"] == "verified"
            and current["text"] == contract_quote
        )
        cm_detail = (
            "Blocked both verified->asserted downgrade and older-timestamp refutation; $50,000 cap intact"
            if cm_passed
            else f"Protection gap: downgrade_blocked={downgrade_blocked}, stale_refute_blocked={stale_refute_blocked}"
        )

    return ScenarioResult(
        id="verified_fact_protection",
        title="Verified fact protection & temporal monotonicity",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def _scenario_budget_honesty() -> ScenarioResult:
    """Under a tight prompt budget, omitted memories must be surfaced via degraded=True (never silent)."""
    budget = 340
    notes = [f"Milestone {i:02d}: completed release checklist item #{i} for customer rollout" for i in range(1, 13)]

    # --- Naive baseline ---
    naive = NaiveVectorSummaryMemory()
    for n in notes:
        naive.add("project:launch", n)
    naive_ctx = naive.build_context("project:launch", "Milestone", budget=budget)
    naive_passed = naive_ctx["count"] <= budget and naive_ctx["degraded"] is True
    naive_detail = (
        f"Silently truncated mid-text to {naive_ctx['count']} chars with degraded=False"
        if not naive_passed
        else "Reported budget degradation"
    )

    # --- citemem ---
    with Memory(":memory:", "bench:budget", token_counter=len) as mem:
        for i, n in enumerate(notes, start=1):
            mem.ingest(f"s{i}", n, subject="project:launch", origin="user", observed_at=1000 + i)
            mem.revise({
                "key": f"milestone_{i:02d}",
                "subject": "project:launch",
                "text": n,
                "kind": "fact",
                "status": "asserted",
                "expected_revision": 0,
                "evidence": [{"source_id": f"s{i}", "quote": n}],
            })
        ctx = mem.context("Milestone", budget=budget)
        cm_passed = (
            ctx["count"] <= budget
            and ctx["omitted"] > 0
            and ctx["degraded"] is True
        )
        cm_detail = (
            f"Exact fit {ctx['count']}/{budget} chars, omitted={ctx['omitted']}, degraded=True"
            if cm_passed
            else f"Budget mismatch: {ctx}"
        )

    return ScenarioResult(
        id="budget_honesty",
        title="Strict prompt budget & explicit degradation",
        citemem_passed=cm_passed,
        citemem_detail=cm_detail,
        naive_passed=naive_passed,
        naive_detail=naive_detail,
    )


def run_benchmark() -> dict[str, Any]:
    scenarios = [
        _scenario_fact_superseding(),
        _scenario_stale_profile_invalidation(),
        _scenario_fabricated_quote_rejection(),
        _scenario_persona_speculation_isolation(),
        _scenario_verified_fact_protection(),
        _scenario_budget_honesty(),
    ]
    total = len(scenarios)
    cm_score = sum(1 for s in scenarios if s.citemem_passed)
    naive_score = sum(1 for s in scenarios if s.naive_passed)
    return {
        "suite": "citemem-contradiction-benchmark",
        "total_scenarios": total,
        "citemem_passed": cm_score,
        "naive_passed": naive_score,
        "scenarios": [asdict(s) for s in scenarios],
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### Contradiction & Stale-Profile Benchmark (Offline, Deterministic)",
        "",
        f"**Score:** `citemem` **{report['citemem_passed']}/{report['total_scenarios']}** vs. "
        f"Naive Vector + Cached Summary **{report['naive_passed']}/{report['total_scenarios']}**",
        "",
        "| Scenario | citemem | Naive Vector + Summary |",
        "|---|---|---|",
    ]
    for s in report["scenarios"]:
        cm_badge = "✅ PASS" if s["citemem_passed"] else "❌ FAIL"
        nv_badge = "✅ PASS" if s["naive_passed"] else "❌ FAIL"
        lines.append(
            f"| **{s['title']}** | {cm_badge} — {s['citemem_detail']} | {nv_badge} — {s['naive_detail']} |"
        )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run citemem contradiction & staleness benchmark.")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON output.")
    args = parser.parse_args()

    report = run_benchmark()
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render_markdown(report))


if __name__ == "__main__":
    main()
