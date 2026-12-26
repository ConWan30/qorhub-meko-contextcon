const state = {
  scenarios: [],
  activeScenarioId: null,
  lastRun: null,
  activeTab: "builder",
};

function esc(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function fetchJSON(url, options = {}) {
  const res = await fetch(url, options);
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.detail || "Request failed");
  }
  return data;
}

async function loadHealth() {
  const health = await fetchJSON("/api/health");
  const modeLabel = health.mode === "meko-cloud" ? "Meko Cloud MCP" : "Offline Mock Mode";
  document.getElementById("pill-mode").textContent = modeLabel;
  document.getElementById("pill-datapack").textContent = "Datapack: " + health.datapack_id.slice(0, 13) + "...";
  document.getElementById("pill-algo").textContent = "Receipts: " + health.algorithm;
  const kbPill = document.getElementById("pill-kb");
  kbPill.textContent = health.kb_ready ? "KB Policy: Indexed" : "KB Policy: Pending";
  kbPill.className = "pill " + (health.kb_ready ? "pill-pass" : "pill-fail");
}

async function loadKBStatus() {
  try {
    const kb = await fetchJSON("/api/kb?limit=4");
    const docId = kb.document_id ? kb.document_id.slice(0, 13) + "..." : "none";
    document.getElementById("kb-doc-badge").textContent = kb.kb_ready
      ? `Policy doc ${kb.filename} (${docId}) indexed`
      : "Policy document not indexed";
    document.getElementById("status-kb").textContent = kb.kb_ready
      ? `${kb.chunks_count} live policy chunks retrieved`
      : "No policy chunks found";
  } catch (err) {
    document.getElementById("status-kb").textContent = "KB lookup error";
  }
}

async function loadScenarios() {
  const data = await fetchJSON("/api/scenarios");
  state.scenarios = data.scenarios || [];
  renderScenarioGrid();
}

function renderScenarioGrid(runningId = null) {
  const grid = document.getElementById("scenario-grid");
  grid.innerHTML = state.scenarios
    .map((sc) => {
      const isPromote = sc.expected_decision === "PROMOTE";
      const badgeClass = isPromote ? "pill-pass" : "pill-fail";
      const activeClass = state.activeScenarioId === sc.id ? "active" : "";
      const busy = runningId !== null;
      const label = runningId === sc.id ? "Running..." : sc.expected_decision;
      return `
        <button class="scenario-btn ${activeClass}" data-scenario="${esc(sc.id)}" ${busy ? "disabled" : ""}>
          <div class="scenario-btn-top">
            <span class="scenario-btn-title">${esc(sc.title)}</span>
            <span class="pill ${badgeClass}">${esc(label)}</span>
          </div>
          <span class="scenario-btn-desc">${esc(sc.summary)}</span>
        </button>
      `;
    })
    .join("");

  grid.querySelectorAll("button[data-scenario]").forEach((btn) => {
    btn.addEventListener("click", () => runScenario(btn.dataset.scenario));
  });
}

async function runScenario(scenarioId) {
  state.activeScenarioId = scenarioId;
  renderScenarioGrid(scenarioId);
  try {
    const result = await fetchJSON(`/api/scenarios/${encodeURIComponent(scenarioId)}/run`, {
      method: "POST",
    });
    state.lastRun = result;
    renderRunResult(result);
    loadMemories();
  } catch (err) {
    alert("Scenario run failed: " + err.message);
  } finally {
    renderScenarioGrid(null);
  }
}

function updateStackTiles(coverage) {
  if (!coverage) return;
  const mem = coverage.shared_memory || {};
  const kb = coverage.knowledge_base_rag || {};
  const art = coverage.content_addressed_artifacts || {};
  const tr = coverage.conversation_traces || {};

  document.getElementById("tile-memory").classList.toggle("active-run", Boolean(mem.active));
  document.getElementById("status-memory").textContent =
    (mem.tools || []).join(", ") +
    ((mem.promoted_memory_ids || []).length ? " (collective veto promoted)" : "");

  document.getElementById("tile-kb").classList.toggle("active-run", Boolean(kb.active));
  document.getElementById("status-kb").textContent =
    `${kb.cited_chunks || 0} policy chunks cited via ${(kb.tools || []).join(", ")}`;

  document.getElementById("tile-artifacts").classList.toggle("active-run", Boolean(art.active));
  document.getElementById("status-artifacts").textContent =
    `${art.count || 0} signed receipts via ${(art.tools || []).join(", ")}`;

  document.getElementById("tile-traces").classList.toggle("active-run", Boolean(tr.active));
  document.getElementById("status-traces").textContent =
    `${(tr.conversation_ids || []).length} traced Meko session(s)`;
}

function renderRunResult(res) {
  const section = document.getElementById("result-section");
  section.hidden = false;

  updateStackTiles(res.meko_stack_coverage);

  document.getElementById("result-scenario-id").textContent = "SCENARIO · " + res.scenario_id;
  document.getElementById("result-title").textContent = res.title;
  document.getElementById("result-summary").textContent = res.summary;

  const box = document.getElementById("decision-box");
  const isPromote = res.actual_decision === "PROMOTE";
  box.className = "decision-box " + (isPromote ? "pass" : "fail");
  document.getElementById("decision-value").textContent = res.actual_decision;

  const metaBar = document.getElementById("run-meta-bar");
  metaBar.innerHTML = [
    ["Datapack", res.datapack_id],
    ["Conversation", res.conversation_id],
    ["Commit SHA", res.commit_sha],
    ["Signing", res.algorithm],
    ["KB Citations", String((res.kb_citations || []).length)],
    ["Meko MCP Calls", String((res.mcp_trace || []).length)],
  ]
    .map(([k, v]) => `<span class="meta-chip"><strong>${esc(k)}:</strong> <code>${esc(v)}</code></span>`)
    .join("");

  const swimlanes = document.getElementById("swimlanes");
  swimlanes.innerHTML = (res.swimlanes || [])
    .map((lane) => {
      const statusClass =
        lane.status === "PROMOTE" || lane.status === "SIGNED" || lane.status === "SIGNED PASS"
          ? "pill-pass"
          : lane.status === "RECORDED" || lane.status === "PROMOTED VETO"
            ? "pill-violet"
            : "pill-fail";
      const tools = (lane.meko_tools || []).map((t) => `<code>${esc(t)}</code>`).join(", ");
      const hashLine = lane.artifact_hash ? `<div>artifact_hash: <code>${esc(lane.artifact_hash)}</code></div>` : "";
      const memLine = lane.memory_id ? `<div>memory_id: <code>${esc(lane.memory_id)}</code></div>` : "";
      return `
        <div class="lane-item">
          <div class="lane-top">
            <span class="lane-seat">${esc(lane.seat)}</span>
            <span class="pill ${statusClass}">${esc(lane.status)}</span>
          </div>
          <p class="lane-action">${esc(lane.action)}</p>
          <div class="lane-ids">
            <div>Meko MCP: ${tools}</div>
            ${memLine}
            ${hashLine}
          </div>
        </div>
      `;
    })
    .join("");

  const checksList = document.getElementById("checks-list");
  checksList.innerHTML = (res.checks || [])
    .map((chk) => {
      const cls = chk.passed ? "pass" : "fail";
      const pill = chk.passed ? "pill-pass" : "pill-fail";
      const word = chk.passed ? "PASS" : "FAIL";
      return `
        <div class="check-item ${cls}">
          <div class="check-top">
            <span class="check-label">${esc(chk.label)}</span>
            <span class="pill ${pill}">${word}</span>
          </div>
          <p class="check-detail">${esc(chk.detail)}</p>
        </div>
      `;
    })
    .join("");

  const kbBox = document.getElementById("kb-citations");
  const cites = res.kb_citations || [];
  if (!cites.length) {
    kbBox.innerHTML = '<p class="muted">No Knowledge Base policy chunks returned for this run.</p>';
  } else {
    kbBox.innerHTML = cites
      .map(
        (c) => `
          <div class="kb-item">
            <div class="kb-item-top">
              <span>${esc(c.section)}</span>
              <span class="pill pill-violet">score ${esc(c.rerank_score)}</span>
            </div>
            <div class="kb-item-meta">Retrieved by <strong>${esc(c.retrieved_by)}</strong> · doc <code>${esc((c.document_id || "").slice(0, 12))}...</code></div>
            <div>${esc(c.excerpt)}</div>
          </div>
        `
      )
      .join("");
  }

  renderInspector();
  section.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderInspector() {
  const pre = document.getElementById("inspector-content");
  if (!state.lastRun) {
    pre.textContent = "Run a scenario to inspect signed receipts and Meko MCP calls.";
    return;
  }
  const tab = state.activeTab;
  let payload = null;
  if (tab === "trace") {
    payload = state.lastRun.mcp_trace;
  } else {
    payload = (state.lastRun.receipts || {})[tab] || { note: "No signed receipt present for this seat in this scenario." };
  }
  pre.textContent = JSON.stringify(payload, null, 2);
}

async function loadMemories() {
  const list = document.getElementById("memories-list");
  const q = document.getElementById("memory-query").value.trim();
  const agent = document.getElementById("memory-agent-filter").value;
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (agent) params.set("agent_id", agent);
  params.set("limit", "15");
  try {
    const data = await fetchJSON("/api/memories?" + params.toString());
    const items = data.memories || [];
    if (!items.length) {
      list.innerHTML = '<p class="muted">No memories matched this query in the datapack yet.</p>';
      return;
    }
    list.innerHTML = items
      .map((m) => {
        const text = m.memory || m.data || "";
        const agentId = m.agent_id || "meko_agent";
        const id = m.id || "";
        const ts = m.created_at || "";
        return `
          <div class="memory-row">
            <div class="memory-row-top">
              <span><strong>${esc(agentId)}</strong> · <code>${esc(id)}</code></span>
              <span>${esc(ts)}</span>
            </div>
            <div class="memory-text">${esc(text)}</div>
          </div>
        `;
      })
      .join("");
  } catch (err) {
    list.innerHTML = `<p class="muted">Could not load memories: ${esc(err.message)}</p>`;
  }
}

function syncPlaygroundFields() {
  const mode = document.getElementById("pg-attack-mode").value;
  document.getElementById("pg-forged-wrap").hidden = mode !== "altered_memory";
  document.getElementById("pg-revoked-wrap").hidden = mode !== "revoked_dependency";
}

document.getElementById("pg-attack-mode").addEventListener("change", syncPlaygroundFields);

document.getElementById("playground-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const btn = document.getElementById("pg-submit-btn");
  const msg = document.getElementById("pg-status-msg");
  const depsRaw = document.getElementById("pg-deps").value;
  const dependencies = depsRaw
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);

  const payload = {
    pr_title: document.getElementById("pg-pr-title").value.trim(),
    commit_sha: document.getElementById("pg-commit-sha").value.trim() || null,
    diff_summary: document.getElementById("pg-diff-summary").value.trim(),
    dependencies: dependencies.length ? dependencies : ["fastapi==0.168.5", "httpx==0.29.0"],
    attack_mode: document.getElementById("pg-attack-mode").value,
    forged_memory_text: document.getElementById("pg-forged-text").value.trim(),
    revoked_dependency: document.getElementById("pg-revoked-dep").value.trim(),
  };

  btn.disabled = true;
  btn.textContent = "Running on Meko Cloud...";
  msg.textContent = "Executing multi-agent handoff, KB policy RAG, and ML-DSA-65 checks...";
  try {
    const result = await fetchJSON("/api/playground/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    state.activeScenarioId = null;
    state.lastRun = result;
    renderScenarioGrid(null);
    renderRunResult(result);
    loadMemories();
    msg.textContent = `Completed: ${result.actual_decision} (${(result.kb_citations || []).length} KB citations, ${(result.mcp_trace || []).length} Meko MCP calls).`;
  } catch (err) {
    msg.textContent = "Error: " + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Red-Team Test Against Meko";
  }
});

document.getElementById("inspector-tabs").addEventListener("click", (ev) => {
  const btn = ev.target.closest("button[data-tab]");
  if (!btn) return;
  state.activeTab = btn.dataset.tab;
  document.querySelectorAll("#inspector-tabs .tab").forEach((t) => {
    t.classList.toggle("active", t === btn);
  });
  renderInspector();
});

document.getElementById("memory-search-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  loadMemories();
});

document.getElementById("btn-refresh-memories").addEventListener("click", () => {
  document.getElementById("memory-query").value = "";
  loadMemories();
});

(async function init() {
  syncPlaygroundFields();
  await Promise.all([loadHealth(), loadKBStatus(), loadScenarios()]);
  await loadMemories();
})();
