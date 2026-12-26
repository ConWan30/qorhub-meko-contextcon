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

function renderRunResult(res) {
  const section = document.getElementById("result-section");
  section.hidden = false;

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
          : lane.status === "RECORDED"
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

  renderInspector();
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
  await Promise.all([loadHealth(), loadScenarios()]);
  await loadMemories();
})();
