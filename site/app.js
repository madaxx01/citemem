/**
 * Interactive UI controller for the citemem documentation & playground site.
 * Works cleanly over file:// or http:// (safe storage, clipboard fallback, single-pass highlighter).
 */

(() => {
  const site = window.CiteMemSite;
  if (!site) return;

  const {
    MemorySim,
    SCENARIOS,
    GUARDRAIL_TESTS,
    HERO_CODE,
    PIPELINE_STAGES,
    TUTORIALS,
    SAMPLES,
    EPISTEMIC_RULES,
    API_REFERENCE,
  } = site;

  const sim = new MemorySim();
  let activeScenarioId = Object.keys(SCENARIOS)[0];
  let stepIndex = 0; // number of steps executed (0..steps.length)
  let activeNamespace = SCENARIOS[activeScenarioId].namespaces[0];
  let activeSearch = "";
  let activeBudget = 900;
  let activePipelineIdx = 0;
  let activeTutorialId = TUTORIALS[0].id;
  let activeSampleId = SAMPLES[0].id;
  let apiFilter = "";
  let customCounter = 1;

  /* ---------- Safe Utilities ---------- */

  function safeStorageGet(key, fallback) {
    try {
      const val = window.localStorage.getItem(key);
      return val !== null ? val : fallback;
    } catch {
      return fallback;
    }
  }

  function safeStorageSet(key, val) {
    try {
      window.localStorage.setItem(key, val);
    } catch {
      // Ignore restricted storage (e.g. strict file:// or private mode)
    }
  }

  function esc(str) {
    return String(str)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  function inlineMd(text) {
    return esc(text)
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  /**
   * Single-pass syntax highlighter that never corrupts strings or comments.
   */
  function highlightCode(code, lang = "python") {
    const src = String(code);
    if (lang === "json") {
      const re = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|\b(\d+(?:\.\d+)?)\b/g;
      let out = "";
      let last = 0;
      let m;
      while ((m = re.exec(src)) !== null) {
        out += esc(src.slice(last, m.index));
        if (m[1]) {
          out += m[2]
            ? `<span class="tok-key">${esc(m[1])}</span>${esc(m[2])}`
            : `<span class="tok-str">${esc(m[1])}</span>`;
        } else if (m[3]) {
          out += `<span class="tok-kw">${esc(m[3])}</span>`;
        } else if (m[4]) {
          out += `<span class="tok-num">${esc(m[4])}</span>`;
        }
        last = re.lastIndex;
      }
      return out + esc(src.slice(last));
    }

    const kwSet =
      lang === "powershell"
        ? new Set(["New-Item", "Out-Null", "uv", "sync", "run", "pytest", "python"])
        : new Set([
            "def", "return", "for", "in", "if", "elif", "else", "with", "as",
            "import", "from", "assert", "raise", "try", "except", "break",
            "continue", "and", "or", "not", "is", "True", "False", "None",
            "dict", "bool", "len", "next", "any", "print", "str",
          ]);

    const tokenRe = /(#[^\n]*|"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_-]*\b)/g;
    let out = "";
    let last = 0;
    let m;
    while ((m = tokenRe.exec(src)) !== null) {
      out += esc(src.slice(last, m.index));
      const tok = m[0];
      if (tok.startsWith("#")) {
        out += `<span class="tok-com">${esc(tok)}</span>`;
      } else if (tok.startsWith('"') || tok.startsWith("'")) {
        out += `<span class="tok-str">${esc(tok)}</span>`;
      } else if (/^\d/.test(tok)) {
        out += `<span class="tok-num">${esc(tok)}</span>`;
      } else if (kwSet.has(tok)) {
        out += `<span class="tok-kw">${esc(tok)}</span>`;
      } else {
        out += esc(tok);
      }
      last = tokenRe.lastIndex;
    }
    return out + esc(src.slice(last));
  }

  function renderCodeBlock(code, filename, lang = "python") {
    const id = `code-${Math.random().toString(36).slice(2, 9)}`;
    return `
      <div class="code-wrap">
        <div class="code-head">
          <span>${esc(filename)}</span>
          <button class="copy-btn" data-copy-target="${id}" type="button">Copy</button>
        </div>
        <pre class="code-body" id="${id}">${highlightCode(code, lang)}</pre>
      </div>
    `;
  }

  function statusBadge(status) {
    const map = {
      verified: "badge-verified",
      refuted: "badge-refuted",
      asserted: "badge-asserted",
      tentative: "badge-tentative",
    };
    return `<span class="badge ${map[status] || "badge-neutral"}">${esc(status)}</span>`;
  }

  async function copyTextReliable(text) {
    if (navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(text);
        return true;
      } catch {
        // Fall through to textarea fallback
      }
    }
    try {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(ta);
      return ok;
    } catch {
      return false;
    }
  }

  /* ---------- Theme ---------- */

  function initTheme() {
    const saved = safeStorageGet("citemem-theme", "light");
    document.documentElement.setAttribute("data-theme", saved);
    const btn = document.getElementById("theme-toggle");
    if (!btn) return;
    btn.textContent = saved === "dark" ? "Light mode" : "Dark mode";
    btn.addEventListener("click", () => {
      const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
      document.documentElement.setAttribute("data-theme", next);
      safeStorageSet("citemem-theme", next);
      btn.textContent = next === "dark" ? "Light mode" : "Dark mode";
    });
  }

  /* ---------- Deterministic Replay for Forward/Backward Stepping ---------- */

  function replayToStep(targetIndex) {
    const scenario = SCENARIOS[activeScenarioId];
    const clamped = Math.max(0, Math.min(targetIndex, scenario.steps.length));
    sim.reset();
    for (let i = 0; i < clamped; i += 1) {
      scenario.steps[i].run(sim);
    }
    stepIndex = clamped;
    renderSimulator();
  }

  /* ---------- Simulator Rendering ---------- */

  function renderSimulator() {
    const scenario = SCENARIOS[activeScenarioId];
    const steps = scenario.steps;
    const scope = sim._scope(activeNamespace);

    // Scenario Tabs
    document.getElementById("sim-scenario-tabs").innerHTML = Object.values(SCENARIOS)
      .map(
        (s) =>
          `<button class="tab-btn ${s.id === activeScenarioId ? "active" : ""}" role="tab" aria-selected="${
            s.id === activeScenarioId
          }" data-scenario="${s.id}" type="button">${esc(s.label)}</button>`
      )
      .join("");

    // Playback buttons
    document.getElementById("sim-prev-btn").disabled = stepIndex <= 0;
    document.getElementById("sim-next-btn").disabled = stepIndex >= steps.length;
    document.getElementById("sim-runall-btn").disabled = stepIndex >= steps.length;

    // Clickable Timeline
    document.getElementById("sim-timeline").innerHTML =
      `<button class="step-pill ${stepIndex === 0 ? "current" : "done"}" data-jump="0" type="button"><span class="step-pill-num">0</span> Start</button>` +
      steps
        .map((st, idx) => {
          const num = idx + 1;
          const cls = num === stepIndex ? "current" : num < stepIndex ? "done" : "";
          return `<button class="step-pill ${cls}" data-jump="${num}" type="button"><span class="step-pill-num">${num}</span> ${esc(
            st.short.replace(/^\d+\.\s*/, "")
          )}</button>`;
        })
        .join("");

    // Step Explanation + Synced Python Code
    if (stepIndex === 0) {
      document.getElementById("sim-step-kicker").textContent = `START · 0 OF ${steps.length} STEPS RUN`;
      document.getElementById("sim-step-title").textContent = scenario.introTitle;
      document.getElementById("sim-step-desc").textContent = scenario.introDesc;
      document.getElementById("sim-step-code").innerHTML = highlightCode(scenario.introCode, "python");
    } else {
      const ran = steps[stepIndex - 1];
      const suffix = stepIndex === steps.length ? " (Scenario complete)" : "";
      document.getElementById("sim-step-kicker").textContent = `STEP ${stepIndex} OF ${steps.length}${suffix}`;
      document.getElementById("sim-step-title").textContent = ran.title;
      document.getElementById("sim-step-desc").textContent = ran.desc;
      document.getElementById("sim-step-code").innerHTML = highlightCode(ran.code, "python");
    }

    // Namespace Switcher with live counts
    const nsNames = scenario.namespaces || ["assessment-A", "assessment-B"];
    const primaryNs = nsNames[0];
    const secondaryNs = nsNames[1] || nsNames[0];
    if (!nsNames.includes(activeNamespace)) {
      activeNamespace = primaryNs;
    }
    document.getElementById("ns-switcher").innerHTML = nsNames
      .map((ns) => {
        const count = sim._scope(ns).sources.length;
        return `<button class="ns-btn ${ns === activeNamespace ? "active" : ""}" data-ns="${ns}" type="button">${esc(
          ns
        )} (${count})</button>`;
      })
      .join("");

    document.getElementById("sim-ns-hint").textContent =
      activeNamespace === secondaryNs && secondaryNs !== primaryNs
        ? `Viewing isolated namespace '${secondaryNs}' — data from '${primaryNs}' never leaks here.`
        : `Switch to '${secondaryNs}' anytime to see strict namespace isolation in the same SQLite file.`;

    // 1. Journal Pane
    const pendingCount = scope.sources.filter((s) => s.seq > scope.checkpoint).length;
    document.getElementById("sim-journal-meta").textContent =
      `checkpoint=${scope.checkpoint} · pending=${pendingCount}`;

    const journalEl = document.getElementById("sim-journal");
    if (!scope.sources.length) {
      journalEl.innerHTML = `<div class="empty-state">No raw sources in <code>${esc(
        activeNamespace
      )}</code> yet. Click <strong>Next Step &rarr;</strong> above or add your own observation below.</div>`;
    } else {
      const consumed = scope.sources.filter((s) => s.seq <= scope.checkpoint);
      const pending = scope.sources.filter((s) => s.seq > scope.checkpoint);
      const renderSrc = (s, isPending) => `
        <div class="source-item ${isPending ? "pending" : "consumed"}">
          <div class="item-meta">
            <strong>#${s.seq} ${esc(s.source_id)}</strong>
            <span class="badge badge-neutral">${esc(s.origin)}</span>
            <span>${esc(s.subject)}</span>
            <span>t=${s.observed_at}</span>
            <span class="badge ${isPending ? "badge-tentative" : "badge-verified"}">${
        isPending ? "pending" : "processed"
      }</span>
          </div>
          <div class="item-text">${esc(s.text)}</div>
        </div>
      `;
      let html = consumed.map((s) => renderSrc(s, false)).join("");
      html += `<div class="checkpoint-divider">CHECKPOINT WATERMARK (seq &le; ${scope.checkpoint})</div>`;
      html += pending.map((s) => renderSrc(s, true)).join("");
      journalEl.innerHTML = html;
    }

    // 2. Structured Memory (with live retrieve(query))
    const allCurrent = sim.currentRecords(activeNamespace);
    const shown = sim.retrieve(activeNamespace, activeSearch);
    document.getElementById("sim-records-meta").textContent = activeSearch.trim()
      ? `${shown.length} match(es) of ${allCurrent.length} current`
      : `${allCurrent.length} current · ${scope.revisions.length} rev(s)`;

    const recordsEl = document.getElementById("sim-records");
    if (!allCurrent.length) {
      recordsEl.innerHTML = `<div class="empty-state">No extracted notes in <code>${esc(
        activeNamespace
      )}</code> yet. Step forward past <code>process_pending()</code> to see quote-backed notes appear here.</div>`;
    } else if (!shown.length) {
      recordsEl.innerHTML = `<div class="empty-state">No notes matched <code>${esc(
        activeSearch
      )}</code> in <code>${esc(activeNamespace)}</code>.</div>`;
    } else {
      recordsEl.innerHTML = shown
        .map((rec) => {
          const hist = sim.history(activeNamespace, rec.subject, rec.key);
          const matchBadge = rec._matchedHistoricalOnly
            ? `<div class="match-note">Matched historical wording from an earlier revision &rarr; returning current truth.</div>`
            : "";
          const verHtml = rec.verification
            ? `<div class="quote-box verified-box"><strong>Verified by ${esc(
                rec.verification.verifier
              )}:</strong> ${esc(rec.verification.policy_reason)}</div>`
            : "";
          const histHtml =
            hist.length > 1
              ? `<div class="history-list">
                  <div class="history-title">Revision history (${hist.length} versions)</div>
                  ${hist
                    .map(
                      (h) => `
                    <div class="history-row ${h.superseded ? "superseded" : ""}">
                      <span>rev ${h.revision}</span>
                      ${statusBadge(h.status)}
                      <span>t=${h.observed_at}</span>
                      <span>${h.superseded ? "superseded" : "current"}</span>
                    </div>
                  `
                    )
                    .join("")}
                </div>`
              : "";

          return `
            <div class="record-item">
              <div class="item-meta">
                <strong>${esc(rec.subject)} / ${esc(rec.key)}</strong>
                <span class="badge badge-neutral">${esc(rec.kind)}</span>
                ${statusBadge(rec.status)}
                <span>rev ${rec.revision} &middot; t=${rec.observed_at}</span>
              </div>
              <div class="item-text">${esc(rec.text)}</div>
              ${matchBadge}
              ${rec.evidence
                .map(
                  (ev) =>
                    `<div class="quote-box"><strong>Quoted from ${esc(ev.source_id)} (${esc(
                      ev.origin
                    )}, t=${ev.observed_at}):</strong> "${esc(ev.quote)}"</div>`
                )
                .join("")}
              ${verHtml}
              ${histHtml}
            </div>
          `;
        })
        .join("");
    }

    // Derived Summaries sub-panel
    const freshArts = scope.artifacts.filter((a) => !a.stale).length;
    const staleArts = scope.artifacts.filter((a) => a.stale).length;
    document.getElementById("sim-artifacts-meta").textContent = `${freshArts} fresh · ${staleArts} stale`;

    const artEl = document.getElementById("sim-artifacts");
    if (!scope.artifacts.length) {
      artEl.innerHTML = `<div class="empty-state">No summaries created in <code>${esc(
        activeNamespace
      )}</code> yet. Switch to <strong>Scenario 2</strong> to watch a summary auto-invalidate when a fact is refuted.</div>`;
    } else {
      artEl.innerHTML = scope.artifacts
        .map(
          (a) => `
          <div class="artifact-item">
            <div class="item-meta">
              <strong>${esc(a.artifact_key)}</strong>
              <span class="badge badge-neutral">${esc(a.kind)} v${a.version}</span>
              ${
                a.stale
                  ? `<span class="badge badge-stale">STALE (excluded from context)</span>`
                  : `<span class="badge badge-verified">FRESH</span>`
              }
            </div>
            <div class="item-text">${esc(a.text)}</div>
            <div class="quote-box">Depends on: ${esc(
              a.dependencies.map((d) => `${d.subject}:${d.key}@rev${d.revision}`).join(", ")
            )}</div>
            ${
              a.stale
                ? `<div class="quote-box stale-box">Auto-invalidated by: ${esc(a.invalidated_reason)}</div>`
                : ""
            }
          </div>
        `
        )
        .join("");
    }

    // 3. Honest Context Builder
    const ctx = sim.context(activeNamespace, activeSearch, activeBudget);
    document.getElementById("sim-budget-val").textContent = `${activeBudget} chars`;

    const pct = Math.min(100, Math.round((ctx.count / Math.max(1, activeBudget)) * 100));
    const fillEl = document.getElementById("sim-budget-fill");
    fillEl.style.width = `${pct}%`;
    fillEl.classList.toggle("warn", ctx.degraded || pct > 90);

    document.getElementById("sim-context-meta").innerHTML = `
      <span class="badge ${ctx.degraded ? "badge-stale" : "badge-verified"}">degraded=${
      ctx.degraded ? "True" : "False"
    }</span>
      <span class="badge badge-neutral">count=${ctx.count} / ${activeBudget}</span>
      <span class="badge badge-neutral">included=${ctx.included_records}/${ctx.total_records}</span>
      <span class="badge badge-neutral">omitted=${ctx.omitted}</span>
      ${ctx.metadata_omitted ? `<span class="badge badge-refuted">metadata_omitted=True</span>` : ""}
    `;

    const reasons = [];
    if (ctx.metadata_omitted) reasons.push("budget is too small even for the JSON metadata header");
    if (ctx.pending > 0) reasons.push(`${ctx.pending} unprocessed source(s) still waiting in the journal`);
    if (ctx.omitted > 0) reasons.push(`${ctx.omitted} current note(s) did not fit in the ${activeBudget}-char budget`);
    if (ctx.omitted_artifacts > 0) reasons.push(`${ctx.omitted_artifacts} fresh summary omitted to stay within budget`);
    if (ctx.stale_artifacts > 0) reasons.push(`${ctx.stale_artifacts} stale summary excluded until re-summarized`);

    document.getElementById("sim-context-explain").innerHTML = reasons.length
      ? `<strong>Why degraded=True:</strong> ${esc(reasons.join(" · "))}.`
      : `<strong>Complete &amp; up to date:</strong> Every matching note${
          ctx.derived_artifacts.length ? " and fresh summary" : ""
        } fits inside your ${activeBudget}-char budget with zero pending sources.`;

    document.getElementById("sim-context-out").textContent = ctx.metadata_omitted
      ? `""  # Empty string returned — check ctx["metadata_omitted"] == True before using!`
      : ctx.text;

    // 4. Activity Log
    document.getElementById("sim-log-count").textContent = String(sim.logs.length);
    const logEl = document.getElementById("sim-log");
    if (!sim.logs.length) {
      logEl.innerHTML = `<div class="empty-state">No events yet. Click Next Step to begin.</div>`;
    } else {
      logEl.innerHTML = sim.logs
        .map(
          (l) => `
          <div class="log-entry">
            <span style="color: var(--text-dim);">${esc(l.ts)}</span>
            <span class="log-${esc(l.level)}">${esc(l.msg)}</span>
          </div>
        `
        )
        .join("");
    }
  }

  function syncComposerDefaults(scenario) {
    const subjEl = document.getElementById("comp-subject");
    const textEl = document.getElementById("comp-text");
    const searchEl = document.getElementById("sim-search-input");
    if (subjEl && scenario.defaultSubject) subjEl.value = scenario.defaultSubject;
    if (textEl && scenario.defaultText) textEl.value = scenario.defaultText;
    if (searchEl && scenario.searchHint) searchEl.placeholder = scenario.searchHint;
  }

  function initSimulator() {
    // Scenario switcher
    document.getElementById("sim-scenario-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-scenario]");
      if (!btn) return;
      activeScenarioId = btn.dataset.scenario;
      const scenario = SCENARIOS[activeScenarioId];
      activeNamespace = scenario.namespaces[0];
      activeSearch = "";
      document.getElementById("sim-search-input").value = "";
      syncComposerDefaults(scenario);
      replayToStep(0);
    });

    // Clickable step pills
    document.getElementById("sim-timeline").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-jump]");
      if (!btn) return;
      activeNamespace = SCENARIOS[activeScenarioId].namespaces[0];
      replayToStep(Number(btn.dataset.jump));
    });

    // Playback buttons
    document.getElementById("sim-prev-btn").addEventListener("click", () => {
      replayToStep(stepIndex - 1);
    });
    document.getElementById("sim-next-btn").addEventListener("click", () => {
      activeNamespace = SCENARIOS[activeScenarioId].namespaces[0];
      const steps = SCENARIOS[activeScenarioId].steps;
      if (stepIndex < steps.length) {
        steps[stepIndex].run(sim);
        stepIndex += 1;
        renderSimulator();
      }
    });
    document.getElementById("sim-runall-btn").addEventListener("click", () => {
      activeNamespace = SCENARIOS[activeScenarioId].namespaces[0];
      const steps = SCENARIOS[activeScenarioId].steps;
      while (stepIndex < steps.length) {
        steps[stepIndex].run(sim);
        stepIndex += 1;
      }
      renderSimulator();
    });
    document.getElementById("sim-reset-btn").addEventListener("click", () => {
      activeNamespace = SCENARIOS[activeScenarioId].namespaces[0];
      activeSearch = "";
      document.getElementById("sim-search-input").value = "";
      replayToStep(0);
    });

    // Namespace switcher
    document.getElementById("ns-switcher").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-ns]");
      if (!btn) return;
      activeNamespace = btn.dataset.ns;
      sim.log("info", `Switched view to namespace '${activeNamespace}'`);
      renderSimulator();
    });

    // Live search box
    const searchInput = document.getElementById("sim-search-input");
    searchInput.addEventListener("input", () => {
      activeSearch = searchInput.value;
      renderSimulator();
    });
    document.getElementById("sim-search-clear").addEventListener("click", () => {
      activeSearch = "";
      searchInput.value = "";
      renderSimulator();
    });

    // Budget slider
    const slider = document.getElementById("sim-budget-slider");
    slider.value = String(activeBudget);
    slider.addEventListener("input", () => {
      activeBudget = Number(slider.value);
      renderSimulator();
    });

    // Custom observation sandbox form
    const form = document.getElementById("composer-form");
    const msgEl = document.getElementById("composer-msg");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      const source_id = document.getElementById("comp-id").value.trim();
      const subject = document.getElementById("comp-subject").value.trim();
      const origin = document.getElementById("comp-origin").value;
      const observed_at = Number(document.getElementById("comp-time").value);
      const text = document.getElementById("comp-text").value.trim();

      try {
        const added = sim.ingest(activeNamespace, { source_id, text, subject, origin, observed_at });
        msgEl.className = "composer-msg ok";
        msgEl.textContent = added
          ? `Ingested '${source_id}' into ${activeNamespace}. Click "2. Process Pending" to extract it!`
          : `'${source_id}' already exists identically (idempotent replay -> False).`;
        if (added) {
          customCounter += 1;
          document.getElementById("comp-id").value = `note-${customCounter}`;
          document.getElementById("comp-time").value = String(observed_at + 10);
        }
        renderSimulator();
      } catch (err) {
        msgEl.className = "composer-msg err";
        msgEl.textContent = err.message;
        renderSimulator();
      }
    });

    document.getElementById("comp-process-btn").addEventListener("click", () => {
      const scope = sim._scope(activeNamespace);
      const pending = scope.sources.filter((s) => s.seq > scope.checkpoint);
      if (!pending.length) {
        msgEl.className = "composer-msg err";
        msgEl.textContent = `No pending sources in ${activeNamespace} — ingest an observation first.`;
        return;
      }
      try {
        const changes = pending.map((src) => {
          const isObs = src.origin === "user" || src.origin === "tool";
          const key = `obs-${src.source_id}`;
          const hist = sim.history(activeNamespace, src.subject, key);
          const expected = hist.length ? hist[hist.length - 1].revision : 0;
          return {
            key,
            subject: src.subject,
            text: src.text,
            kind: isObs ? "fact" : "hypothesis",
            status: isObs ? "asserted" : "tentative",
            expected_revision: expected,
            evidence: [{ source_id: src.source_id, quote: src.text }],
          };
        });
        const count = sim.applyExtraction(activeNamespace, {
          processed_ids: pending.map((s) => s.source_id),
          changes,
        });
        msgEl.className = "composer-msg ok";
        msgEl.textContent = `Processed ${count} pending source(s) in ${activeNamespace} (tool/user -> asserted fact, agent/persona -> tentative guess).`;
        renderSimulator();
      } catch (err) {
        msgEl.className = "composer-msg err";
        msgEl.textContent = err.message;
        renderSimulator();
      }
    });

    // Isolated Guardrail Tests
    const guardrailBtns = document.getElementById("sim-guardrails");
    const guardrailResult = document.getElementById("sim-guardrail-result");
    guardrailBtns.innerHTML = GUARDRAIL_TESTS.map(
      (g) => `<button class="btn btn-sm btn-danger" data-guardrail="${g.id}" type="button">Try: ${esc(g.label)}</button>`
    ).join("");

    guardrailBtns.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-guardrail]");
      if (!btn) return;
      const test = GUARDRAIL_TESTS.find((g) => g.id === btn.dataset.guardrail);
      if (!test) return;

      let errMsg = "(unexpectedly succeeded)";
      try {
        test.runIsolated();
      } catch (err) {
        errMsg = err.message;
      }

      sim.log("err", `[Isolated Safety Test: ${test.label}] ${errMsg}`);
      guardrailResult.hidden = false;
      guardrailResult.innerHTML = `
        <div class="guardrail-result-head">
          <span class="badge badge-refuted">BLOCKED (FAIL-CLOSED)</span>
          <strong>${esc(test.label)}</strong>
          <span class="badge badge-verified">Database &amp; checkpoint unchanged</span>
        </div>
        <p><strong>What was attempted:</strong> ${esc(test.attempted)}</p>
        <pre class="sim-mini-code">${highlightCode(test.snippet, "python")}</pre>
        <div class="guardrail-error-line">${esc(errMsg)}</div>
        <p><strong>Why citemem blocks this:</strong> ${esc(test.why)}</p>
      `;
      renderSimulator();
    });

    // Start at Step 2 so visitors immediately see a live journal, quote-backed note, and context
    syncComposerDefaults(SCENARIOS[activeScenarioId]);
    replayToStep(2);
  }

  /* ---------- Pipeline ---------- */

  function renderPipeline() {
    document.getElementById("pipeline-nodes").innerHTML = PIPELINE_STAGES.map(
      (s, i) => `
      <button class="pipe-node ${i === activePipelineIdx ? "active" : ""}" data-pipe="${i}" type="button">
        <div class="pipe-num">STEP ${esc(s.num)}</div>
        <div class="pipe-name">${esc(s.name)}</div>
        <div class="pipe-sub">${esc(s.sub)}</div>
      </button>
    `
    ).join("");

    const stage = PIPELINE_STAGES[activePipelineIdx];
    document.getElementById("pipeline-detail").innerHTML = `
      <h3>
        <span>${esc(stage.num)}. ${esc(stage.name)}</span>
        <span class="badge badge-neutral">${esc(stage.module)}</span>
        <span class="badge badge-asserted">${esc(stage.tx)}</span>
      </h3>
      <p>${inlineMd(stage.summary)}</p>
      <div class="pipe-facts">
        ${stage.guarantees.map((g) => `<span class="badge badge-verified">&check; ${esc(g)}</span>`).join("")}
      </div>
    `;
  }

  function initPipeline() {
    document.getElementById("pipeline-nodes").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-pipe]");
      if (!btn) return;
      activePipelineIdx = Number(btn.dataset.pipe);
      renderPipeline();
    });
    renderPipeline();
  }

  /* ---------- Guides & Examples ---------- */

  function renderTutorials() {
    document.getElementById("tutorial-tabs").innerHTML = TUTORIALS.map(
      (t) =>
        `<button class="tab-btn ${t.id === activeTutorialId ? "active" : ""}" role="tab" aria-selected="${
          t.id === activeTutorialId
        }" data-tutorial="${t.id}" type="button">${esc(t.title)}</button>`
    ).join("");

    const tut = TUTORIALS.find((t) => t.id === activeTutorialId);
    document.getElementById("tutorial-content").innerHTML = `
      <div class="tutorial-meta">
        <span class="badge badge-asserted">${esc(tut.level)}</span>
        <span class="badge badge-neutral">${esc(tut.time)}</span>
      </div>
      <h3 style="margin: 0 0 8px;">${esc(tut.title)}</h3>
      <p style="margin: 0; color: var(--text-muted);">${inlineMd(tut.goal)}</p>
      <div class="callout">${inlineMd(tut.callout)}</div>
      <div class="tutorial-steps">
        ${tut.steps
          .map(
            (st) => `
          <div class="step-block">
            <h4>${esc(st.heading)}</h4>
            <p>${inlineMd(st.body)}</p>
            ${renderCodeBlock(st.code, st.filename, st.lang)}
          </div>
        `
          )
          .join("")}
      </div>
    `;
  }

  function initTutorials() {
    document.getElementById("tutorial-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-tutorial]");
      if (!btn) return;
      activeTutorialId = btn.dataset.tutorial;
      renderTutorials();
    });
    renderTutorials();
  }

  function renderSamples() {
    document.getElementById("sample-tabs").innerHTML = SAMPLES.map(
      (s) =>
        `<button class="tab-btn ${s.id === activeSampleId ? "active" : ""}" role="tab" aria-selected="${
          s.id === activeSampleId
        }" data-sample="${s.id}" type="button">${esc(s.title)}</button>`
    ).join("");

    const sample = SAMPLES.find((s) => s.id === activeSampleId);
    document.getElementById("sample-content").innerHTML = `
      <div class="tutorial-meta">
        <span class="badge badge-verified">${esc(sample.badge)}</span>
        <span class="badge badge-neutral">Run: ${esc(sample.runCmd)}</span>
      </div>
      <h3 style="margin: 0 0 6px;">${esc(sample.title)}</h3>
      <p style="margin: 0 0 12px; color: var(--text-muted);">${inlineMd(sample.desc)}</p>
      ${renderCodeBlock(sample.code, sample.badge, "python")}
    `;
  }

  function initSamples() {
    document.getElementById("sample-tabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-sample]");
      if (!btn) return;
      activeSampleId = btn.dataset.sample;
      renderSamples();
    });
    renderSamples();
  }

  /* ---------- Rules & Searchable API Reference ---------- */

  function renderReference() {
    document.getElementById("epistemic-tbody").innerHTML = EPISTEMIC_RULES.map(
      (r) => `
      <tr>
        <td><code>${esc(r.kind)}</code></td>
        <td>${statusBadge(r.status)}</td>
        <td>${inlineMd(r.origins)}</td>
        <td>${inlineMd(r.quoteRule)}</td>
        <td>${inlineMd(r.timeRule)}</td>
      </tr>
    `
    ).join("");

    renderApiTable();
  }

  function renderApiTable() {
    const q = apiFilter.trim().toLowerCase();
    const rows = q
      ? API_REFERENCE.filter(
          (a) =>
            a.method.toLowerCase().includes(q) ||
            a.returns.toLowerCase().includes(q) ||
            a.desc.toLowerCase().includes(q)
        )
      : API_REFERENCE;

    document.getElementById("api-filter-count").textContent = `${rows.length} of ${API_REFERENCE.length} methods`;
    document.getElementById("api-tbody").innerHTML = rows.length
      ? rows
          .map(
            (a) => `
        <tr>
          <td><code>${esc(a.method)}</code></td>
          <td><code>${esc(a.returns)}</code></td>
          <td>${inlineMd(a.desc)}</td>
        </tr>
      `
          )
          .join("")
      : `<tr><td colspan="3" style="color: var(--text-dim);">No methods matched "${esc(apiFilter)}".</td></tr>`;
  }

  function initApiFilter() {
    const input = document.getElementById("api-filter-input");
    input.addEventListener("input", () => {
      apiFilter = input.value;
      renderApiTable();
    });
  }

  /* ---------- Copy Buttons & Navigation ---------- */

  function initCopyButtons() {
    document.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-copy-target]");
      if (!btn) return;
      const pre = document.getElementById(btn.dataset.copyTarget);
      if (!pre) return;
      const ok = await copyTextReliable(pre.textContent || "");
      const prev = btn.textContent;
      btn.textContent = ok ? "Copied!" : "Select & Ctrl+C";
      setTimeout(() => {
        btn.textContent = prev;
      }, 1500);
    });
  }

  function initNav() {
    const nav = document.getElementById("topnav");
    const toggle = document.getElementById("menu-toggle");
    toggle.addEventListener("click", () => {
      const open = nav.classList.toggle("open");
      toggle.setAttribute("aria-expanded", String(open));
    });

    const links = Array.from(document.querySelectorAll(".nav-link"));
    links.forEach((l) =>
      l.addEventListener("click", () => {
        nav.classList.remove("open");
        toggle.setAttribute("aria-expanded", "false");
      })
    );

    if ("IntersectionObserver" in window) {
      const sections = links
        .map((l) => {
          const href = l.getAttribute("href") || "";
          return href.startsWith("#") ? document.querySelector(href) : null;
        })
        .filter(Boolean);
      const observer = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (entry.isIntersecting) {
              links.forEach((l) =>
                l.classList.toggle("active", l.getAttribute("href") === `#${entry.target.id}`)
              );
            }
          }
        },
        { rootMargin: "-22% 0px -65% 0px" }
      );
      sections.forEach((s) => observer.observe(s));
    }
  }

  /* ---------- Boot ---------- */

  document.addEventListener("DOMContentLoaded", () => {
    const heroPre = document.getElementById("hero-code-pre");
    if (heroPre) heroPre.innerHTML = highlightCode(HERO_CODE, "python");

    initTheme();
    initSimulator();
    initPipeline();
    initTutorials();
    initSamples();
    renderReference();
    initApiFilter();
    initCopyButtons();
    initNav();
  });
})();
