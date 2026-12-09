/**
 * Deterministic browser engine mirroring citemem v0.2.0 invariants.
 * Pure offline simulation — no live model calls, no external dependencies.
 */

(() => {
  window.CiteMemSite = window.CiteMemSite || {};

  class MemorySim {
    constructor() {
      this.reset();
    }

    reset() {
      this.seqCounter = 0;
      this.scopes = {
        "assessment-A": this._emptyScope("assessment-A"),
        "assessment-B": this._emptyScope("assessment-B"),
      };
      this.logs = [];
    }

    _emptyScope(namespace) {
      return {
        namespace,
        checkpoint: 0,
        generation: 0,
        sources: [],
        revisions: [],
        artifacts: [],
      };
    }

    _scope(ns) {
      if (!this.scopes[ns]) {
        this.scopes[ns] = this._emptyScope(ns);
      }
      return this.scopes[ns];
    }

    log(level, msg) {
      this.logs.unshift({
        level,
        msg,
        ts: new Date().toLocaleTimeString([], { hour12: false }),
      });
      if (this.logs.length > 50) this.logs.pop();
    }

    ingest(ns, { source_id, text, subject, origin, observed_at }) {
      if (!source_id || !String(source_id).trim() || !text || !String(text).trim() || !subject || !String(subject).trim()) {
        const err = "ValueError: source ID, text, and subject must be nonempty strings";
        this.log("err", err);
        throw new Error(err);
      }
      if (!["user", "tool", "agent", "persona"].includes(origin)) {
        const err = "ValueError: origin must be user, tool, agent, or persona";
        this.log("err", err);
        throw new Error(err);
      }
      if (typeof observed_at !== "number" || !Number.isFinite(observed_at)) {
        const err = "ValueError: observed_at must be finite UTC Unix seconds";
        this.log("err", err);
        throw new Error(err);
      }

      const scope = this._scope(ns);
      const existing = scope.sources.find((s) => s.source_id === source_id);
      if (existing) {
        const same =
          existing.text === text &&
          existing.subject === subject &&
          existing.origin === origin &&
          existing.observed_at === observed_at;
        if (!same) {
          const err = `ValueError: source ID collision for '${source_id}' in namespace '${ns}'`;
          this.log("err", err);
          throw new Error(err);
        }
        this.log("info", `ingest('${source_id}') -> False (identical replay ignored)`);
        return false;
      }

      this.seqCounter += 1;
      scope.sources.push({
        seq: this.seqCounter,
        namespace: ns,
        source_id,
        text,
        subject,
        origin,
        observed_at,
      });
      this.log("ok", `ingest('${source_id}', origin='${origin}', t=${observed_at}) -> True [seq=${this.seqCounter}]`);
      return true;
    }

    history(ns, subject, key) {
      const scope = this._scope(ns);
      const items = scope.revisions
        .filter((r) => r.subject === subject && r.key === key)
        .sort((a, b) => a.revision - b.revision);
      return items.map((r, i) => ({
        ...r,
        superseded: i < items.length - 1,
      }));
    }

    currentRecords(ns) {
      const scope = this._scope(ns);
      const latest = new Map();
      for (const r of scope.revisions) {
        const id = `${r.subject}::${r.key}`;
        const prev = latest.get(id);
        if (!prev || r.revision > prev.revision) {
          latest.set(id, r);
        }
      }
      return Array.from(latest.values()).sort((a, b) => {
        if (b.observed_at !== a.observed_at) return b.observed_at - a.observed_at;
        if (a.subject !== b.subject) return a.subject.localeCompare(b.subject);
        return a.key.localeCompare(b.key);
      });
    }

    /**
     * Case-insensitive AND lexical search across BOTH current and historical versions,
     * returning ONLY the current conclusion (matching src/citemem/memory.py).
     */
    retrieve(ns, query = "") {
      const terms = String(query || "")
        .trim()
        .toLowerCase()
        .split(/\s+/)
        .filter(Boolean);

      const current = this.currentRecords(ns);
      if (!terms.length) {
        return current.map((r) => ({ ...r, _matchedHistoricalOnly: false }));
      }

      const matchesVersion = (ver) => {
        const hay = [ver.subject, ver.key, ver.text].join(" ").toLowerCase();
        return terms.every((t) => hay.includes(t));
      };

      const hits = [];
      for (const rec of current) {
        if (matchesVersion(rec)) {
          hits.push({ ...rec, _matchedHistoricalOnly: false });
          continue;
        }
        const hist = this.history(ns, rec.subject, rec.key);
        if (hist.some((h) => matchesVersion(h))) {
          hits.push({ ...rec, _matchedHistoricalOnly: true });
        }
      }
      return hits;
    }

    _invalidateArtifacts(scope, subject, key, reason) {
      let count = 0;
      for (const art of scope.artifacts) {
        if (art.stale) continue;
        const depMatch = art.dependencies.some(
          (d) => d.subject === subject && (key === null || d.key === key)
        );
        const scopeMatch = art.subject === null || art.subject === subject;
        if (depMatch || scopeMatch) {
          art.stale = true;
          art.invalidated_reason = reason;
          count += 1;
        }
      }
      return count;
    }

    applyExtraction(ns, { processed_ids, changes }) {
      const scope = this._scope(ns);
      const pending = scope.sources.filter((s) => s.seq > scope.checkpoint);
      const expectedIds = pending.slice(0, processed_ids.length).map((s) => s.source_id);

      if (
        processed_ids.length === 0 ||
        processed_ids.length !== expectedIds.length ||
        processed_ids.some((id, idx) => id !== expectedIds[idx])
      ) {
        const err = "ValueError: response must completely acknowledge the ordered new sources";
        this.log("err", err);
        throw new Error(err);
      }

      const batch = pending.slice(0, processed_ids.length);
      const batchIdSet = new Set(processed_ids);
      const staged = [];
      const seenIdentities = new Set();

      for (const ch of changes) {
        if (ch.status === "verified") {
          const err = "ValueError: invalid kind/status; verified requires a separate verification policy";
          this.log("err", err);
          throw new Error(err);
        }
        const validPair =
          (ch.kind === "hypothesis" && (ch.status === "tentative" || ch.status === "refuted")) ||
          (ch.kind === "fact" && (ch.status === "asserted" || ch.status === "refuted"));
        if (!validPair) {
          const err = "ValueError: invalid kind/status combination";
          this.log("err", err);
          throw new Error(err);
        }

        const identity = `${ch.subject}::${ch.key}`;
        if (seenIdentities.has(identity)) {
          const err = `ValueError: duplicate change for (${ch.subject}, ${ch.key})`;
          this.log("err", err);
          throw new Error(err);
        }
        seenIdentities.add(identity);

        const hist = this.history(ns, ch.subject, ch.key);
        const current = hist.length ? hist[hist.length - 1] : null;
        const expectedRev = current ? current.revision : 0;

        if (ch.expected_revision !== expectedRev) {
          const err = `RuntimeError: expected_revision=${ch.expected_revision} does not match current revision=${expectedRev}`;
          this.log("err", err);
          throw new Error(err);
        }
        if (current && current.kind !== ch.kind) {
          const err = `ValueError: key kind cannot change from '${current.kind}' to '${ch.kind}'`;
          this.log("err", err);
          throw new Error(err);
        }
        if (!Array.isArray(ch.evidence) || ch.evidence.length === 0) {
          const err = "ValueError: nonempty evidence required";
          this.log("err", err);
          throw new Error(err);
        }

        const resolvedEvidence = [];
        let hasNewSource = false;
        for (const ev of ch.evidence) {
          const src = scope.sources.find((s) => s.source_id === ev.source_id);
          if (!src) {
            const err = `ValueError: evidence source '${ev.source_id}' outside scoped snapshot`;
            this.log("err", err);
            throw new Error(err);
          }
          if (src.subject !== ch.subject) {
            const err = `ValueError: evidence subject mismatch for '${ev.source_id}'`;
            this.log("err", err);
            throw new Error(err);
          }
          if (!ev.quote || !String(ev.quote).trim() || !src.text.includes(ev.quote)) {
            const err = `ValueError: evidence quote "${ev.quote}" is not a verbatim substring of '${ev.source_id}'`;
            this.log("err", err);
            throw new Error(err);
          }
          if ((ch.kind === "fact" || ch.status === "refuted") && src.origin !== "user" && src.origin !== "tool") {
            const err = "ValueError: generated claims cannot verify or refute observations";
            this.log("err", err);
            throw new Error(err);
          }
          if (batchIdSet.has(src.source_id)) hasNewSource = true;
          resolvedEvidence.push({
            source_id: src.source_id,
            origin: src.origin,
            observed_at: src.observed_at,
            quote: ev.quote,
            seq: src.seq,
          });
        }

        if (!hasNewSource) {
          const err = "ValueError: change requires new source support; overlap is context only";
          this.log("err", err);
          throw new Error(err);
        }

        let observedAt;
        if (ch.kind === "fact" && ch.status === "asserted") {
          const matchingNew = resolvedEvidence.filter(
            (e) => e.quote === ch.text && batchIdSet.has(e.source_id)
          );
          if (!matchingNew.length) {
            const err = "ValueError: asserted fact text must exactly match a new supporting quote";
            this.log("err", err);
            throw new Error(err);
          }
          observedAt = Math.max(...matchingNew.map((e) => e.observed_at));
        } else if (ch.kind === "hypothesis") {
          const obsEv = resolvedEvidence.filter((e) => e.origin === "user" || e.origin === "tool");
          const timed = obsEv.length ? obsEv : resolvedEvidence.filter((e) => batchIdSet.has(e.source_id));
          observedAt = Math.max(...timed.map((e) => e.observed_at));
        } else {
          const freshEv = resolvedEvidence.filter((e) => batchIdSet.has(e.source_id));
          observedAt = Math.max(...freshEv.map((e) => e.observed_at));
        }

        if (current) {
          if (ch.kind === "hypothesis" && ch.status === "refuted") {
            const obsTimes = hist.flatMap((h) =>
              h.evidence
                .filter((e) => e.origin === "user" || e.origin === "tool")
                .map((e) => e.observed_at)
            );
            const obsFloor = obsTimes.length ? Math.max(...obsTimes) : -Infinity;
            if (resolvedEvidence.some((e) => e.observed_at <= obsFloor)) {
              const err = `ValueError: refutation evidence must be strictly newer than observational floor (t=${obsFloor})`;
              this.log("err", err);
              throw new Error(err);
            }
          } else {
            if (resolvedEvidence.some((e) => e.observed_at <= current.observed_at)) {
              const err = `ValueError: stale evidence (must be strictly newer than current t=${current.observed_at})`;
              this.log("err", err);
              throw new Error(err);
            }
          }
        }

        staged.push({
          namespace: ns,
          subject: ch.subject,
          key: ch.key,
          revision: expectedRev + 1,
          text: ch.text,
          kind: ch.kind,
          status: ch.status,
          observed_at: observedAt,
          evidence: resolvedEvidence,
        });
      }

      // Atomic commit
      for (const rec of staged) {
        scope.revisions.push(rec);
        this._invalidateArtifacts(scope, rec.subject, rec.key, `revision:${rec.subject}:${rec.key}@rev${rec.revision}`);
      }
      scope.checkpoint = batch[batch.length - 1].seq;
      scope.generation += 1;
      this.log(
        "ok",
        `process_pending() -> ${batch.length} source(s) consumed, ${staged.length} revision(s) committed [checkpoint=${scope.checkpoint}, gen=${scope.generation}]`
      );
      return batch.length;
    }

    verify(ns, { subject, key, expected_revision, evidence, verifier, reason, policyApproved = true }) {
      const scope = this._scope(ns);
      const hist = this.history(ns, subject, key);
      const current = hist.length ? hist[hist.length - 1] : null;
      if (!current || current.revision !== expected_revision) {
        const err = "RuntimeError: revision conflict";
        this.log("err", err);
        throw new Error(err);
      }
      if (current.kind !== "fact" || current.status !== "asserted") {
        const err = "ValueError: only asserted facts can be verified";
        this.log("err", err);
        throw new Error(err);
      }
      if (!policyApproved) {
        const err = "ValueError: verification policy rejected request";
        this.log("err", err);
        throw new Error(err);
      }

      const resolvedEvidence = evidence.map((ev) => {
        const src = scope.sources.find((s) => s.source_id === ev.source_id);
        if (!src || src.subject !== subject || !src.text.includes(ev.quote)) {
          const err = "ValueError: invalid verification evidence quote";
          this.log("err", err);
          throw new Error(err);
        }
        if (src.origin !== "user" && src.origin !== "tool") {
          const err = "ValueError: generated claims cannot verify observations";
          this.log("err", err);
          throw new Error(err);
        }
        if (src.observed_at < current.observed_at) {
          const err = "ValueError: stale verification evidence cannot verify newer asserted fact";
          this.log("err", err);
          throw new Error(err);
        }
        return {
          source_id: src.source_id,
          origin: src.origin,
          observed_at: src.observed_at,
          quote: ev.quote,
          seq: src.seq,
        };
      });

      const newRev = current.revision + 1;
      const obsAt = Math.max(current.observed_at, ...resolvedEvidence.map((e) => e.observed_at));
      scope.revisions.push({
        namespace: ns,
        subject,
        key,
        revision: newRev,
        text: current.text,
        kind: "fact",
        status: "verified",
        observed_at: obsAt,
        evidence: resolvedEvidence,
        verification: {
          verifier,
          reason,
          policy_reason: "independent scanner corroborated asserted banner",
          verified_at: obsAt,
        },
      });
      this._invalidateArtifacts(scope, subject, key, `verified:${subject}:${key}@rev${newRev}`);
      scope.generation += 1;
      this.log("ok", `verify('${subject}', '${key}', verifier='${verifier}') -> rev ${newRev} [status=verified]`);
    }

    summarize(ns, { subject, artifact_key, text }) {
      const scope = this._scope(ns);
      const records = this.currentRecords(ns).filter((r) => !subject || r.subject === subject);
      if (!records.length) {
        const err = "ValueError: no current records available to summarize";
        this.log("err", err);
        throw new Error(err);
      }
      const deps = records.map((r) => ({ subject: r.subject, key: r.key, revision: r.revision }));
      const existing = scope.artifacts.find((a) => a.artifact_key === artifact_key);
      const version = existing ? existing.version + 1 : 1;
      const obsAt = Math.max(...records.map((r) => r.observed_at));
      const art = {
        namespace: ns,
        kind: subject ? "subject_profile" : "summary",
        artifact_key,
        subject,
        version,
        text,
        dependencies: deps,
        source_checkpoint: scope.checkpoint,
        source_generation: scope.generation,
        observed_at: obsAt,
        stale: false,
        invalidated_reason: null,
      };
      if (existing) {
        Object.assign(existing, art);
      } else {
        scope.artifacts.push(art);
      }
      this.log("ok", `summarize(subject='${subject}') -> ${art.kind} v${version} [deps=${deps.length}, fresh]`);
    }

    pruneSources(ns, { before_observed_at, keep_referenced = true }) {
      const scope = this._scope(ns);
      const referenced = new Set();
      if (keep_referenced) {
        for (const r of scope.revisions) {
          for (const ev of r.evidence) referenced.add(ev.source_id);
        }
      }
      let deleted = 0;
      let skippedRef = 0;
      let skippedPending = 0;
      scope.sources = scope.sources.filter((s) => {
        if (s.observed_at >= before_observed_at) return true;
        if (s.seq > scope.checkpoint) {
          skippedPending += 1;
          return true;
        }
        if (keep_referenced && referenced.has(s.source_id)) {
          skippedRef += 1;
          return true;
        }
        deleted += 1;
        return false;
      });
      if (deleted > 0) scope.generation += 1;
      this.log(
        "ok",
        `prune_sources(before=${before_observed_at}) -> deleted=${deleted}, kept_referenced=${skippedRef}, kept_pending=${skippedPending}`
      );
    }

    /**
     * Exact mirror of src/citemem/context.py:
     * tries (all records + N..1 fresh artifacts), then (M..0 records + 0 artifacts),
     * measuring the ENTIRE serialized candidate string with len().
     */
    context(ns, query = "", budget = 900) {
      const scope = this._scope(ns);
      const pending = scope.sources.filter((s) => s.seq > scope.checkpoint).length;
      const latest = scope.sources.length ? Math.max(...scope.sources.map((s) => s.observed_at)) : null;
      const consumed = scope.sources.filter((s) => s.seq <= scope.checkpoint);
      const latestConsumed = consumed.length ? Math.max(...consumed.map((s) => s.observed_at)) : null;

      const records = this.retrieve(ns, query).map(({ _matchedHistoricalOnly, ...clean }) => clean);
      const freshArtifacts = scope.artifacts.filter((a) => !a.stale);
      const staleCount = scope.artifacts.filter((a) => a.stale).length;

      const candidates = [];
      if (freshArtifacts.length) {
        for (let a = freshArtifacts.length; a >= 1; a -= 1) {
          candidates.push([records.length, a]);
        }
      }
      for (let r = records.length; r >= 0; r -= 1) {
        candidates.push([r, 0]);
      }

      for (const [recSize, artSize] of candidates) {
        const omitted = records.length - recSize;
        const omittedArtifacts = freshArtifacts.length - artSize;
        const keptArts = freshArtifacts.slice(0, artSize);
        const descriptors = keptArts.map((a) => ({
          kind: a.kind,
          artifact_key: a.artifact_key,
          subject: a.subject,
          version: a.version,
          observed_at: a.observed_at,
        }));
        const meta = {
          checkpoint: scope.checkpoint,
          counter: "fixture-character-count (NOT model tokens)",
          degraded: Boolean(omitted || omittedArtifacts || staleCount || pending),
          derived_artifacts: descriptors,
          latest_consumed_source_observed_at: latestConsumed,
          latest_source_observed_at: latest,
          metadata_omitted: false,
          namespace: ns,
          omitted,
          pending,
        };
        const body = [];
        for (const r of records.slice(0, recSize)) {
          body.push(
            JSON.stringify({
              subject: r.subject,
              key: r.key,
              kind: r.kind,
              status: r.status,
              revision: r.revision,
              observed_at: r.observed_at,
              text: r.text,
              evidence: r.evidence.map((e) => ({ source_id: e.source_id, quote: e.quote })),
            })
          );
        }
        for (const a of keptArts) {
          body.push(
            JSON.stringify({
              kind: a.kind,
              artifact_key: a.artifact_key,
              version: a.version,
              text: a.text,
            })
          );
        }
        const text = JSON.stringify(meta) + (body.length ? "\n" + body.join("\n") : "");
        if (text.length <= budget) {
          return {
            ...meta,
            text,
            count: text.length,
            omitted_artifacts: omittedArtifacts,
            stale_artifacts: staleCount,
            included_records: recSize,
            total_records: records.length,
          };
        }
      }

      return {
        checkpoint: scope.checkpoint,
        counter: "fixture-character-count (NOT model tokens)",
        degraded: true,
        derived_artifacts: [],
        latest_consumed_source_observed_at: latestConsumed,
        latest_source_observed_at: latest,
        metadata_omitted: true,
        namespace: ns,
        omitted: records.length,
        omitted_artifacts: freshArtifacts.length,
        pending,
        stale_artifacts: staleCount,
        included_records: 0,
        total_records: records.length,
        text: "",
        count: 0,
      };
    }
  }

  const SCENARIOS = {
    support: {
      id: "support",
      label: "Scenario 1: Support Ticket Triage",
      namespaces: ["tenant:acme", "tenant:globex"],
      defaultSubject: "account:acme-prod",
      defaultText: "Webhook retry queue drained cleanly (0 failed events)",
      searchHint: "Try searching memory (e.g. gateway, webhook, TLS)...",
      introTitle: "Ready to run Scenario 1 (from examples/support_agent_memory.py)",
      introDesc:
        "A customer reports checkout timeouts. Watch citemem record a cautious hypothesis, overturn it when a worker log reveals an expired TLS certificate, keep full history, and isolate tenant:globex.",
      introCode: `# Open SQLite memory locked to namespace "tenant:acme"
# See examples/adapters/ for OpenAI, Anthropic, Gemini & tiktoken adapters
memory = Memory(
    "support.sqlite3", "tenant:acme",
    completion=openai_adapter, token_counter=len, wal=True,
)`,
      steps: [
        {
          short: "1. Ingest ticket",
          title: "Save the customer's support ticket to the raw log",
          desc: "We ingest a user ticket reporting checkout webhook timeouts at t=1000. It lands in the journal as pending — nothing is extracted yet until process_pending() runs. Notice context() immediately reports degraded=True because 1 source is pending.",
          code: `memory.ingest(
    "ticket-101",
    "Customer reports checkout webhook timeouts since 09:00 UTC",
    subject="account:acme-prod",
    origin="user",
    observed_at=1000,
)`,
          run(sim) {
            sim.ingest("tenant:acme", {
              source_id: "ticket-101",
              text: "Customer reports checkout webhook timeouts since 09:00 UTC",
              subject: "account:acme-prod",
              origin: "user",
              observed_at: 1000,
            });
          },
        },
        {
          short: "2. Extract guess",
          title: "Record a cautious tentative hypothesis (rev 1)",
          desc: "process_pending() hands the batch to your completion adapter, verifies the exact quote from ticket-101, commits rev 1 as a tentative hypothesis, and moves the checkpoint to #1. Context is now fresh (degraded=False).",
          code: `memory.process_pending(max_sources=1)
# -> consumes 1 source
# -> stores hypothesis(status="tentative", rev=1) citing "ticket-101"`,
          run(sim) {
            sim.applyExtraction("tenant:acme", {
              processed_ids: ["ticket-101"],
              changes: [
                {
                  key: "checkout-root-cause",
                  subject: "account:acme-prod",
                  text: "Possible payment gateway outage causing checkout webhook timeouts",
                  kind: "hypothesis",
                  status: "tentative",
                  expected_revision: 0,
                  evidence: [
                    {
                      source_id: "ticket-101",
                      quote: "Customer reports checkout webhook timeouts since 09:00 UTC",
                    },
                  ],
                },
              ],
            });
          },
        },
        {
          short: "3. Ingest log",
          title: "A diagnostic tool log contradicts the initial guess",
          desc: "Twenty seconds later (t=1020), a worker log shows the real problem is an expired TLS certificate on the customer's webhook endpoint — not the payment gateway. It enters the log as pending #2 while rev 1 stays untouched.",
          code: `memory.ingest(
    "diag-102",
    "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
    subject="account:acme-prod",
    origin="tool",
    observed_at=1020,
)`,
          run(sim) {
            sim.ingest("tenant:acme", {
              source_id: "diag-102",
              text: "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
              subject: "account:acme-prod",
              origin: "tool",
              observed_at: 1020,
            });
          },
        },
        {
          short: "4. Refute & quote",
          title: "Overturn rev 1 and record a verbatim fact (rev 2)",
          desc: "process_pending() checks that diag-102 (t=1020) is newer than ticket-101 (t=1000), refutes the gateway hypothesis, and stores the exact log line as an asserted fact. Try typing 'gateway' in the search box: it matches rev 1's old wording and returns rev 2's refuted truth!",
          code: `memory.process_pending(max_sources=1, overlap=1)
# -> checkout-root-cause rev 2 (refuted) supersedes rev 1 (tentative)
# -> webhook-tls-issue rev 1 (asserted fact) stores verbatim log quote`,
          run(sim) {
            sim.applyExtraction("tenant:acme", {
              processed_ids: ["diag-102"],
              changes: [
                {
                  key: "checkout-root-cause",
                  subject: "account:acme-prod",
                  text: "Not a payment gateway outage: worker logs show an expired webhook TLS certificate",
                  kind: "hypothesis",
                  status: "refuted",
                  expected_revision: 1,
                  evidence: [
                    {
                      source_id: "diag-102",
                      quote: "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
                    },
                  ],
                },
                {
                  key: "webhook-tls-issue",
                  subject: "account:acme-prod",
                  text: "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 0,
                  evidence: [
                    {
                      source_id: "diag-102",
                      quote: "webhook-worker error: TLS certificate expired on api-hooks.acme.example",
                    },
                  ],
                },
              ],
            });
          },
        },
        {
          short: "5. Replay & isolate",
          title: "Idempotent restart replay (and tenant isolation!)",
          desc: "Re-ingesting the identical 'ticket-101' returns False — no duplicate row, and the refuted conclusion is never resurrected. Now click 'tenant:globex' in the namespace bar above to confirm zero cross-tenant data leakage.",
          code: `# Idempotent replay after restart:
assert memory.ingest("ticket-101", "Customer reports checkout webhook timeouts since 09:00 UTC",
                     subject="account:acme-prod", origin="user", observed_at=1000) is False
# Another tenant in the same SQLite file sees nothing:
# Memory(db, "tenant:globex", token_counter=len).retrieve("webhook") == []`,
          run(sim) {
            sim.ingest("tenant:acme", {
              source_id: "ticket-101",
              text: "Customer reports checkout webhook timeouts since 09:00 UTC",
              subject: "account:acme-prod",
              origin: "user",
              observed_at: 1000,
            });
          },
        },
      ],
    },

    incident: {
      id: "incident",
      label: "Scenario 2: SRE Verify, Summarize & Auto-Invalidate",
      namespaces: ["incident:2027-0412", "incident:2027-0413"],
      defaultSubject: "service:checkout-api",
      defaultText: "Synthetic probe healthy across all regions (p99=95ms)",
      searchHint: "Try searching memory (e.g. DNS, checkout-api, latency)...",
      introTitle: "Ready to run Scenario 2 (Verify, Summarize & Auto-Invalidate)",
      introDesc:
        "See the full operational lifecycle on an SRE outage: extract a verbatim fact, promote it to verified with an on-call policy, build a shift-handoff summary, watch mitigation automatically mark that summary STALE, and prune noisy healthchecks.",
      introCode: `# See examples/adapters/ for ready-made LLM & tiktoken adapters
memory = Memory(
    "incidents.sqlite3", "incident:2027-0412",
    completion=openai_adapter, token_counter=len,
    verification_policy=oncall_policy,
    summarizer=handoff_summarizer, wal=True,
)`,
      steps: [
        {
          short: "1. Ingest 3 logs",
          title: "Ingest routine healthcheck noise, an alert, and a probe",
          desc: "Three tool logs arrive at t=900, 1000, and 1005. Notice how 'health-0' (t=900) is routine noise we can safely prune later without losing evidence.",
          code: `memory.ingest("health-0", "Routine healthcheck OK", subject="service:checkout-api", origin="tool", observed_at=900)
memory.ingest("dns-err", "Upstream DNS resolver timing out in us-east-1c", subject="service:checkout-api", origin="tool", observed_at=1000)
memory.ingest("probe-2", "Secondary probe confirms: Upstream DNS resolver timing out in us-east-1c",
              subject="service:checkout-api", origin="tool", observed_at=1005)`,
          run(sim) {
            sim.ingest("incident:2027-0412", {
              source_id: "health-0",
              text: "Routine healthcheck OK",
              subject: "service:checkout-api",
              origin: "tool",
              observed_at: 900,
            });
            sim.ingest("incident:2027-0412", {
              source_id: "dns-err",
              text: "Upstream DNS resolver timing out in us-east-1c",
              subject: "service:checkout-api",
              origin: "tool",
              observed_at: 1000,
            });
            sim.ingest("incident:2027-0412", {
              source_id: "probe-2",
              text: "Secondary probe confirms: Upstream DNS resolver timing out in us-east-1c",
              subject: "service:checkout-api",
              origin: "tool",
              observed_at: 1005,
            });
          },
        },
        {
          short: "2. Extract fact",
          title: "Store a direct quoted outage fact (status='asserted', rev 1)",
          desc: "All 3 pending logs are processed in one batch. Because kind='fact' and status='asserted', citemem enforces that the fact's text equals the exact quote. 'health-0' produces no note.",
          code: `memory.process_pending()
# -> consumes 3 sources; creates fact(status="asserted", rev=1)
# -> text == exact quote "Upstream DNS resolver timing out in us-east-1c"`,
          run(sim) {
            sim.applyExtraction("incident:2027-0412", {
              processed_ids: ["health-0", "dns-err", "probe-2"],
              changes: [
                {
                  key: "dns-outage",
                  subject: "service:checkout-api",
                  text: "Upstream DNS resolver timing out in us-east-1c",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 0,
                  evidence: [
                    {
                      source_id: "dns-err",
                      quote: "Upstream DNS resolver timing out in us-east-1c",
                    },
                  ],
                },
              ],
            });
          },
        },
        {
          short: "3. Host verify()",
          title: "Promote to verified via on-call verification_policy (rev 2)",
          desc: "LLMs can never self-verify. Your host code calls memory.verify() with corroborating evidence from 'probe-2', and your verification_policy approves 'oncall-sre'.",
          code: `memory.verify(
    "service:checkout-api", "dns-outage",
    expected_revision=1,
    evidence=[{"source_id": "probe-2", "quote": "Upstream DNS resolver timing out in us-east-1c"}],
    verifier="oncall-sre",
    reason="corroborated by independent regional probe",
)`,
          run(sim) {
            sim.verify("incident:2027-0412", {
              subject: "service:checkout-api",
              key: "dns-outage",
              expected_revision: 1,
              evidence: [
                {
                  source_id: "probe-2",
                  quote: "Upstream DNS resolver timing out in us-east-1c",
                },
              ],
              verifier: "oncall-sre",
              reason: "corroborated by independent regional probe",
              policyApproved: true,
            });
          },
        },
        {
          short: "4. Summarize",
          title: "Build a dependency-tracked shift-handoff summary",
          desc: "summarize() creates a FRESH subject profile tied explicitly to (service:checkout-api, dns-outage @ rev 2). Look at the Context Builder below: it packs the authoritative fact first, then the summary if budget allows.",
          code: `profile = memory.summarize(subject="service:checkout-api")
# -> based_on: [{"subject": "service:checkout-api", "key": "dns-outage", "revision": 2}]
# -> stale: False`,
          run(sim) {
            sim.summarize("incident:2027-0412", {
              subject: "service:checkout-api",
              artifact_key: "service:checkout-api",
              text: "Handoff[service:checkout-api]: dns-outage(verified): Upstream DNS resolver timing out in us-east-1c",
            });
          },
        },
        {
          short: "5. Resolve & stale!",
          title: "Mitigation refutes the outage and auto-invalidates the summary!",
          desc: "Traffic is shifted away from the broken DNS pool at t=1020 and refutes the outage (rev 3). In the EXACT same SQLite commit, the shift-handoff summary flips to STALE and is excluded from context() (reporting degraded=True, stale_artifacts=1).",
          code: `memory.ingest("mitigated", "Traffic shifted off us-east-1c DNS pool; p99 back to 110ms",
              subject="service:checkout-api", origin="tool", observed_at=1020)
memory.process_pending()
# -> rev 3 (refuted) committed AND summary marked stale=True atomically!`,
          run(sim) {
            sim.ingest("incident:2027-0412", {
              source_id: "mitigated",
              text: "Traffic shifted off us-east-1c DNS pool; p99 back to 110ms",
              subject: "service:checkout-api",
              origin: "tool",
              observed_at: 1020,
            });
            sim.applyExtraction("incident:2027-0412", {
              processed_ids: ["mitigated"],
              changes: [
                {
                  key: "dns-outage",
                  subject: "service:checkout-api",
                  text: "Traffic shifted off us-east-1c DNS pool; p99 back to 110ms",
                  kind: "fact",
                  status: "refuted",
                  expected_revision: 2,
                  evidence: [
                    {
                      source_id: "mitigated",
                      quote: "Traffic shifted off us-east-1c DNS pool; p99 back to 110ms",
                    },
                  ],
                },
              ],
            });
          },
        },
        {
          short: "6. Prune noise",
          title: "Clean up old unreferenced logs without losing proof",
          desc: "prune_sources(before_observed_at=950) deletes the old 'health-0' noise (t=900) while preserving every source still cited as evidence by any revision.",
          code: `memory.prune_sources(before_observed_at=950, keep_referenced=True)
# -> deletes "health-0" (t=900); preserves cited evidence ("dns-err", "probe-2", "mitigated")`,
          run(sim) {
            sim.pruneSources("incident:2027-0412", {
              before_observed_at: 950,
              keep_referenced: true,
            });
          },
        },
      ],
    },

    sales: {
      id: "sales",
      label: "Scenario 3: Sales Account Handoff",
      namespaces: ["account:acme-studio", "account:juniper-goods"],
      defaultSubject: "Acme Studio",
      defaultText: "Legal approved standard MSA terms for 25 seats",
      searchHint: "Try searching memory (e.g. Jordan, Priya, seats)...",
      introTitle: "Ready to run Scenario 3 (Python behind the Sales Desk demo)",
      introDesc:
        "See the exact SQLite memory operations powering the Acme Studio sales desk on index.html: ingest discovery notes, update the proposal recipient when an email arrives, keep Jordan Lee as technical contact, and isolate Juniper Goods.",
      introCode: `# Open SQLite memory locked to namespace "account:acme-studio"
# See examples/adapters/ for OpenAI, Anthropic, Gemini & tiktoken adapters
memory = Memory(
    "sales.sqlite3", "account:acme-studio",
    completion=openai_adapter, token_counter=len,
)`,
      steps: [
        {
          short: "1. Discovery notes",
          title: "Ingest the initial discovery call notes",
          desc: "A sales rep logs initial discovery notes for Acme Studio: Jordan Lee is both the proposal recipient and technical contact, with pricing promised for 25 seats by Friday.",
          code: `memory.ingest(
    "proposal-0",
    "Proposal recipient: Jordan Lee. Our commitment: pricing for 25 seats by Friday. Technical contact: Jordan Lee.",
    subject="Acme Studio",
    origin="user",
    observed_at=1000,
)`,
          run(sim) {
            sim.ingest("account:acme-studio", {
              source_id: "proposal-0",
              text: "Proposal recipient: Jordan Lee. Our commitment: pricing for 25 seats by Friday. Technical contact: Jordan Lee.",
              subject: "Acme Studio",
              origin: "user",
              observed_at: 1000,
            });
          },
        },
        {
          short: "2. Extract brief",
          title: "Store quote-backed account facts (rev 1)",
          desc: "process_pending() extracts three separate keys (recipient, terms, technical) — each backed by an exact quote from proposal-0.",
          code: `memory.process_pending(max_sources=1)
# -> recipient="Jordan Lee", terms="pricing for 25 seats by Friday", technical="Jordan Lee"`,
          run(sim) {
            sim.applyExtraction("account:acme-studio", {
              processed_ids: ["proposal-0"],
              changes: [
                {
                  key: "recipient",
                  subject: "Acme Studio",
                  text: "Jordan Lee",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 0,
                  evidence: [{ source_id: "proposal-0", quote: "Jordan Lee" }],
                },
                {
                  key: "terms",
                  subject: "Acme Studio",
                  text: "pricing for 25 seats by Friday",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 0,
                  evidence: [{ source_id: "proposal-0", quote: "pricing for 25 seats by Friday" }],
                },
                {
                  key: "technical",
                  subject: "Acme Studio",
                  text: "Jordan Lee",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 0,
                  evidence: [{ source_id: "proposal-0", quote: "Jordan Lee" }],
                },
              ],
            });
          },
        },
        {
          short: "3. Email arrives",
          title: "Customer emails a new purchasing contact",
          desc: "Next day (t=1050), Jordan Lee emails to say Priya Shah is now handling purchasing while Jordan stays the technical contact.",
          code: `memory.ingest(
    "proposal-1",
    "Priya Shah is handling purchasing now. Please send her the proposal. I'll still be your technical contact.",
    subject="Acme Studio",
    origin="user",
    observed_at=1050,
)`,
          run(sim) {
            sim.ingest("account:acme-studio", {
              source_id: "proposal-1",
              text: "Priya Shah is handling purchasing now. Please send her the proposal. I'll still be your technical contact.",
              subject: "Acme Studio",
              origin: "user",
              observed_at: 1050,
            });
          },
        },
        {
          short: "4. Update recipient",
          title: "Revise ONLY recipient to Priya Shah (rev 2)",
          desc: "Only 'recipient' advances to rev 2 ('Priya Shah'); 'technical' stays 'Jordan Lee' and 'terms' stays unchanged. Search 'Jordan' below: retrieve() still finds the updated 'recipient' record via its rev 1 history!",
          code: `memory.process_pending(max_sources=1, overlap=1)
# -> recipient rev 2: "Priya Shah" (supersedes rev 1: "Jordan Lee")
# -> technical rev 1: "Jordan Lee" (unchanged)`,
          run(sim) {
            sim.applyExtraction("account:acme-studio", {
              processed_ids: ["proposal-1"],
              changes: [
                {
                  key: "recipient",
                  subject: "Acme Studio",
                  text: "Priya Shah",
                  kind: "fact",
                  status: "asserted",
                  expected_revision: 1,
                  evidence: [{ source_id: "proposal-1", quote: "Priya Shah" }],
                },
              ],
            });
          },
        },
      ],
    },
  };

  /**
   * Isolated safety tests: each runs on a fresh scratch MemorySim so clicking them
   * ALWAYS succeeds in demonstrating the rejection without breaking the walkthrough!
   */
  const GUARDRAIL_TESTS = [
    {
      id: "bad-quote",
      label: "Fake Quote",
      attempted: "The tool output said 'Server: Nginx/1.24', but the LLM tried to cite a made-up quote 'Server: Apache/2.2'.",
      why: "Every quote is checked verbatim against the stored source text before anything is committed. Hallucinated quotes fail closed immediately.",
      snippet: `changes=[{"key": "banner", "text": "Server: Apache/2.2", "kind": "fact",
          "status": "asserted", "evidence": [{"source_id": "src-1", "quote": "Server: Apache/2.2"}]}]`,
      runIsolated() {
        const scratch = new MemorySim();
        scratch.ingest("sandbox", {
          source_id: "src-1",
          text: "Server: Nginx/1.24",
          subject: "host:demo",
          origin: "tool",
          observed_at: 2000,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["src-1"],
          changes: [
            {
              key: "banner",
              subject: "host:demo",
              text: "Server: Apache/2.2",
              kind: "fact",
              status: "asserted",
              expected_revision: 0,
              evidence: [{ source_id: "src-1", quote: "Server: Apache/2.2" }],
            },
          ],
        });
      },
    },
    {
      id: "self-verify",
      label: "LLM Self-Verification",
      attempted: "During process_pending(), the LLM tried to write status='verified' directly.",
      why: "Extraction can only create tentative guesses or asserted quotes. Marking a fact 'verified' is strictly reserved for your own code via memory.verify() + verification_policy.",
      snippet: `changes=[{"key": "banner", "kind": "fact", "status": "verified", ...}]`,
      runIsolated() {
        const scratch = new MemorySim();
        scratch.ingest("sandbox", {
          source_id: "src-1",
          text: "Server: OldHTTP/1.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 2000,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["src-1"],
          changes: [
            {
              key: "banner",
              subject: "host:demo",
              text: "Server: OldHTTP/1.0",
              kind: "fact",
              status: "verified",
              expected_revision: 0,
              evidence: [{ source_id: "src-1", quote: "Server: OldHTTP/1.0" }],
            },
          ],
        });
      },
    },
    {
      id: "stale-time",
      label: "Outdated Evidence",
      attempted: "A memory note already exists from t=1010, and a batch tried to overwrite it using an older log from t=950.",
      why: "Updates normally require strictly newer evidence timestamps so delayed or cached logs cannot silently roll back newer reality.",
      snippet: `# Current note is at t=1010; attempting update with evidence from t=950`,
      runIsolated() {
        const scratch = new MemorySim();
        scratch.ingest("sandbox", {
          source_id: "new-1",
          text: "Server: ModernHTTP/2.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 1010,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["new-1"],
          changes: [
            {
              key: "banner",
              subject: "host:demo",
              text: "Server: ModernHTTP/2.0",
              kind: "fact",
              status: "asserted",
              expected_revision: 0,
              evidence: [{ source_id: "new-1", quote: "Server: ModernHTTP/2.0" }],
            },
          ],
        });
        scratch.ingest("sandbox", {
          source_id: "old-cached",
          text: "Server: OldHTTP/1.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 950,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["old-cached"],
          changes: [
            {
              key: "banner",
              subject: "host:demo",
              text: "Server: OldHTTP/1.0",
              kind: "fact",
              status: "asserted",
              expected_revision: 1,
              evidence: [{ source_id: "old-cached", quote: "Server: OldHTTP/1.0" }],
            },
          ],
        });
      },
    },
    {
      id: "id-collision",
      label: "Tampered Source ID",
      attempted: "Tried to re-ingest source_id='banner' with modified text ('TAMPERED TEXT').",
      why: "Source IDs are immutable within a namespace. Re-ingesting the exact same source returns False (safe retry); changing its content raises ValueError to protect audit provenance.",
      snippet: `memory.ingest("banner", "TAMPERED TEXT", subject="host:demo", origin="tool", observed_at=1000)`,
      runIsolated() {
        const scratch = new MemorySim();
        scratch.ingest("sandbox", {
          source_id: "banner",
          text: "Server: OldHTTP/1.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 1000,
        });
        scratch.ingest("sandbox", {
          source_id: "banner",
          text: "TAMPERED TEXT",
          subject: "host:demo",
          origin: "tool",
          observed_at: 1000,
        });
      },
    },
    {
      id: "kind-change",
      label: "Turn Guess into Fact",
      attempted: "Tried to change an existing key ('service-vuln') from kind='hypothesis' into kind='fact'.",
      why: "A key's kind is permanent. Guesses cannot silently morph into facts — record a separately named fact key if you later observe direct proof.",
      snippet: `# rev 1 was kind="hypothesis"; rev 2 attempts kind="fact" on the same key`,
      runIsolated() {
        const scratch = new MemorySim();
        scratch.ingest("sandbox", {
          source_id: "src-1",
          text: "Server: OldHTTP/1.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 1000,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["src-1"],
          changes: [
            {
              key: "service-vuln",
              subject: "host:demo",
              text: "OldHTTP/1.0 might be vulnerable",
              kind: "hypothesis",
              status: "tentative",
              expected_revision: 0,
              evidence: [{ source_id: "src-1", quote: "Server: OldHTTP/1.0" }],
            },
          ],
        });
        scratch.ingest("sandbox", {
          source_id: "src-2",
          text: "Server: OldHTTP/1.0",
          subject: "host:demo",
          origin: "tool",
          observed_at: 1020,
        });
        scratch.applyExtraction("sandbox", {
          processed_ids: ["src-2"],
          changes: [
            {
              key: "service-vuln",
              subject: "host:demo",
              text: "Server: OldHTTP/1.0",
              kind: "fact",
              status: "asserted",
              expected_revision: 1,
              evidence: [{ source_id: "src-2", quote: "Server: OldHTTP/1.0" }],
            },
          ],
        });
      },
    },
  ];

  Object.assign(window.CiteMemSite, { MemorySim, SCENARIOS, GUARDRAIL_TESTS });
})();
