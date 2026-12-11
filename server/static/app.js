/* relate-rca live console — vanilla JS, no build step.
   Everything talks to the FastAPI same-origin APIs which wrap the embedded
   Relate store (data/incident_world.rl). */
"use strict";

const $ = (id) => document.getElementById(id);
const state = {
  world: null,
  graph: null,
  incidents: [],
  current: null,       // incident id
  detail: null,        // /api/incident/{id}
  run: null,           // last agent run for current incident
  cy: null,
  cases: [],           // agent memory list
  playback: { steps: [], idx: -1, timer: null, playing: false },
};

/* ---------------- helpers ---------------- */
async function api(path, opts = {}) {
  const res = await fetch(path, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    let msg = `${res.status}`;
    try { msg = (await res.json()).detail || msg; } catch { /* keep */ }
    throw new Error(msg);
  }
  return res.json();
}

function toast(msg, kind = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = `toast ${kind}`;
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 4200);
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

/* ---------------- tabs ---------------- */
function wireTabs() {
  $("tabs").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-tab]");
    if (!btn) return;
    document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b === btn));
    document.querySelectorAll("main .tab").forEach((t) =>
      t.classList.toggle("active", t.id === `tab-${btn.dataset.tab}`));
    if (btn.dataset.tab === "trace") refreshTraceIncidents();
    if (btn.dataset.tab === "ingest") refreshIngestedList();
    if (btn.dataset.tab === "eval") loadEvalResults();
    if (btn.dataset.tab === "graph" && state.cy) setTimeout(() => state.cy.resize(), 30);
  });
}

/* ---------------- world + graph ---------------- */
function renderStatChips() {
  const c = state.world.counts;
  const chip = (n, label) => `<div class="stat-chip"><b>${n.toLocaleString()}</b><span>${label}</span></div>`;
  $("statChips").innerHTML =
    chip(c.services, "services") +
    chip(c.calls, "CALLS edges") +
    chip(c.deploys, "deploys") +
    chip(c.incidents, "incidents") +
    chip(c.alerts, "alerts") +
    chip(c.log_lines, "logs") +
    `<div class="stat-chip memory"><b>${c.cases}</b><span>Memory: Active (${c.cases} cases)</span></div>`;
}

async function loadWorld() {
  state.world = await api("/api/world");
  $("brainChip").textContent = `Brain: ${state.world.brain}${state.world.llm_provider ? ":" + state.world.llm_provider : ""} - ${state.world.store_path}`;
  renderStatChips();
  const n = state.world?.counts?.incidents;
  const el = $("evalIncidentCount");
  if (el && n != null) el.textContent = String(n);
}

async function loadGraph() {
  state.graph = await api("/api/graph");
  const els = [];
  for (const s of state.graph.services) {
    const p = state.graph.positions[s.name] || { x: 0.5, y: 0.5 };
    els.push({
      group: "nodes",
      data: { id: s.name, kind: s.kind, team: s.team, tier: s.tier, slo: s.slo_p99_ms },
      position: { x: p.x * 1500, y: p.y * 850 },
      classes: s.kind === "external" ? "external" : "",
    });
  }
  for (const e of state.graph.edges) {
    els.push({ group: "edges", data: { id: `${e.source}->${e.target}`, source: e.source, target: e.target } });
  }
  state.cy = cytoscape({
    container: $("cy"),
    elements: els,
    layout: { name: "preset", fit: true, padding: 36 },
    minZoom: 0.25, maxZoom: 2.5, wheelSensitivity: 0.18,
    style: [
      {
        selector: "node",
        style: {
          width: 24, height: 24,
          "background-color": "#8b5cf6",
          "border-width": 1.6, "border-color": "rgba(255,255,255,.85)",
          label: "data(id)",
          color: "#dbe4f0", "font-size": 10.5, "font-family": "Inter, sans-serif",
          "text-valign": "bottom", "text-margin-y": 9,
          "text-background-color": "#0a0e1a", "text-background-opacity": 0.75,
          "text-background-padding": 2, "text-background-shape": "roundrectangle",
          underlayColor: "#8b5cf6", underlayOpacity: 0.22, underlayPadding: 4,
        },
      },
      {
        selector: "node.external",
        style: { width: 18, height: 18, "background-color": "#4f6b96", "border-color": "rgba(255,255,255,.5)" },
      },
      {
        selector: "node.alerting",
        style: {
          "border-color": "#f59e0b", "border-width": 3.4,
          underlayColor: "#f59e0b", underlayOpacity: 0.5, underlayPadding: 10,
        },
      },
      {
        selector: "node.cand",
        style: {
          "background-color": "#a78bfa", "border-width": 2.6, "border-color": "#e9d5ff",
          underlayColor: "#a78bfa", underlayOpacity: 0.55, underlayPadding: 9,
        },
      },
      {
        selector: "node.path",
        style: {
          "background-color": "#22d3ee", "border-width": 2.4, "border-color": "#fff",
          underlayColor: "#22d3ee", underlayOpacity: 0.6, underlayPadding: 11,
          color: "#a5f3fc",
        },
      },
      {
        selector: "node.root",
        style: {
          width: 34, height: 34, "background-color": "#f85560", "border-width": 2.6, "border-color": "#fff",
          underlayColor: "#f85560", underlayOpacity: 0.65, underlayPadding: 18,
          color: "#ffb3bc", "font-weight": 700,
        },
      },
      {
        selector: "node.dim",
        style: { opacity: 0.18, "border-width": 1, underlayOpacity: 0 },
      },
      {
        selector: "edge",
        style: {
          width: 1.4, "line-color": "#3a4668",
          "target-arrow-color": "#3a4668", "target-arrow-shape": "triangle",
          "arrow-scale": 0.75, "curve-style": "bezier", opacity: 0.65,
        },
      },
      {
        selector: "edge.pathEdge",
        style: {
          width: 3.6, "line-color": "#22d3ee", "target-arrow-color": "#22d3ee",
          "arrow-scale": 1.1, opacity: 1,
          underlayColor: "#22d3ee", underlayOpacity: 0.35, underlayPadding: 4,
        },
      },
      { selector: "edge.dim", style: { opacity: 0.06 } },
    ],
  });
  state.cy.on("tap", "node", (evt) => openNodePanel(evt.target.id()));
  state.cy.on("tap", (evt) => { if (evt.target === state.cy) $("nodePanel").classList.add("hidden"); });
  // keep the graph fitted when the container size changes (and once on load)
  const ro = new ResizeObserver(() => {
    if (!state.cy) return;
    state.cy.resize();
    state.cy.fit(state.cy.elements(), 36);
  });
  ro.observe($("cy"));
}

/* ---------------- incident selection ---------------- */
async function loadIncidents() {
  const data = await api("/api/incidents");
  state.incidents = data.incidents;
  const sel = $("incidentSelect");
  sel.innerHTML = state.incidents.map((i) => {
    const live = i.source ? " · live" : "";
    const mark = i.showcase ? " ★" : "";
    return `<option value="${esc(i.incident_id)}">${esc(i.incident_id)}${mark}${live}</option>`;
  }).join("");
  const showcase = state.incidents.find((i) => i.showcase) || state.incidents[0];
  if (showcase) { sel.value = showcase.incident_id; await selectIncident(showcase.incident_id); }
}

function loudestAlert(alerts) {
  const rank = { critical: 4, high: 3, medium: 2, low: 1 };
  return [...alerts].sort((a, b) => (rank[b.severity] || 0) - (rank[a.severity] || 0))[0];
}

async function selectIncident(iid) {
  state.current = iid;
  const sel = $("incidentSelect");
  if (sel.value !== iid) sel.value = iid;
  state.detail = await api(`/api/incident/${iid}`);
  state.run = null;
  stopPlayback();
  resetCyVisual();
  const inc = state.detail.incident;
  const live = !!inc.source;
  $("incTitle").textContent = live && inc.title ? `${iid}: ${inc.title}` : `${iid}: Paging Alert Storm`;
  const la = loudestAlert(state.detail.alerts);
  $("incImpact").textContent = la
    ? `${la.service} (${la.metric} ${la.value}${la.metric.includes("pct") ? "%" : "ms"})`
    : "no alerts attached";
  const gtInfo = inc.ground_truth || {};
  const gt = gtInfo.root_cause_service;
  $("incRoot").textContent = gt
    ? `${gt} via ${gtInfo.change_id || "?"} (${gtInfo.change_type || "unknown"})`
    : "unknown — real-world mode";
  renderVerdict(null);
  $("phaseMsg").textContent = live
    ? "ingested live · agent verdict stored on :Run audit node"
    : "pick an incident, then run the agent";
  const latestRun = (state.detail.runs || [])[0];
  if (latestRun) {
    const data = await api(`/api/run/${latestRun.run_id}`);
    const run = data.run;
    state.run = {
      trace: (run.steps || []).map((s) => ({ node: s.node, message: s.message, detail: s.detail, tool_calls: s.tool_calls })),
      verdict: {
        root_cause_service: run.verdict_service, change_id: run.verdict_change_id,
        change_type: run.verdict_change_type, confidence: run.confidence,
        evidence_path: run.evidence_path || [],
      },
      run_id: run.run_id,
    };
    renderVerdict(state.run);
  }
}

function renderVerdict(run) {
  const el = $("incVerdict");
  const fb = $("feedbackActions");
  if (!run || !run.verdict || !run.verdict.root_cause_service) {
    el.className = "verdict";
    el.textContent = "No agent verdict yet — run the agent.";
    if (fb) fb.classList.add("hidden");
    return;
  }
  if (fb) fb.classList.remove("hidden");
  const pmBtn = $("viewPostmortemBtn");
  if (pmBtn) pmBtn.classList.toggle("hidden", !(run && run.postmortem_md));
  const v = run.verdict;
  const gt = (state.detail.incident.ground_truth || {}).root_cause_service;
  const base = `Agent: ${v.root_cause_service} via ${v.change_id || "N/A"} (conf ${Math.round((v.confidence || 0) * 100)}%) · run ${run.run_id}`;
  let statusLine = base;
  if (!gt) {
    el.className = "verdict live";
    statusLine += " · ground truth unknown (live incident)";
  } else if (gt === v.root_cause_service) {
    el.className = "verdict ok";
    statusLine += " · OK matches ground truth";
  } else {
    el.className = "verdict bad";
    statusLine += ` · ✗ ground truth says ${gt}`;
  }
  const blast = (v.blast_radius || []).length ? `<div class="muted small" style="margin-top:4px"><b>Blast radius:</b> ${esc(v.blast_radius.join(", "))}</div>` : "";
  const rem = v.remediation ? `<div class="muted small" style="margin-top:3px"><b>Remediation:</b> ${esc(v.remediation)}</div>` : "";
  el.innerHTML = `<div>${esc(statusLine)}</div>${blast}${rem}`;
}

/* ---------------- graph visuals ---------------- */
function resetCyVisual() {
  if (!state.cy) return;
  state.cy.elements().removeClass("alerting cand path root dim pathEdge");
  state.cy.edges().removeClass("pathEdge dim");
  state.cy.nodes().removeClass("dim");
}

function applyAlertHighlights() {
  const alerting = [...new Set((state.detail.alerts || []).map((a) => a.service))];
  alerting.forEach((n) => {
    const node = state.cy.getElementById(n);
    if (node.length) node.addClass("alerting");
  });
  return alerting;
}

/* ---------------- playback ---------------- */
const PHASE_CYPHER = (iid) => ({
  triage: `MATCH (i:Incident {incident_id:'${iid}'})-[:HAS_ALERT]->(a)-[:ON]->(s) RETURN s.name, a.severity`,
  localize: `MATCH (v:Service)-[:CALLS*1..2]->(d) WHERE v.name IN $loud RETURN DISTINCT d.name`,
  correlate: `MATCH (d:Deploy)-[:SHIPPED]->(s) WHERE d.ts <= $onset + 10min AND d.ts >= $onset - 90min RETURN d.change_id, s.name`,
  verify: `MATCH p = shortestPath((victim)-[:CALLS*1..5]->(root)) RETURN [n IN nodes(p) | n.name]`,
  remember: `MATCH (c:Case)-[:BLAMES]->(s) RETURN c.incident_id, s.name, c.confidence`,
  report: `MATCH (r:Run)-[:RUN_OF]->(:Incident) RETURN r.verdict_service, r.confidence`,
});

function buildPlaybackSteps(run) {
  const iid = state.current;
  const steps = [];
  for (const t of run.trace || []) {
    steps.push({ node: t.node, message: t.message, detail: t.detail, apply: () => {} });
  }
  const byNode = Object.fromEntries((run.trace || []).map((t) => [t.node, t]));
  steps.forEach((s) => {
    if (s.node === "triage") {
      s.apply = () => { resetCyVisual(); const a = applyAlertHighlights(); void a; };
    } else if (s.node === "localize") {
      s.apply = () => {
        const cands = (run.candidates || []).map((c) => c.service);
        if (!cands.length) return;
        state.cy.nodes().addClass("dim").removeClass("cand");
        cands.forEach((n) => { const el = state.cy.getElementById(n); if (el.length) el.removeClass("dim").addClass("cand"); });
      };
    } else if (s.node === "correlate") {
      s.apply = () => {
        const hyps = run.hypotheses || [];
        state.cy.nodes().removeClass("cand").addClass("dim");
        hyps.slice(0, 6).forEach((h) => {
          const el = state.cy.getElementById(h.service);
          if (el.length) el.removeClass("dim").addClass("cand");
        });
      };
    } else if (s.node === "verify") {
      s.apply = () => {
        const path = (run.verdict && run.verdict.evidence_path) || [];
        resetCyVisual();
        applyAlertHighlights();
        state.cy.edges().addClass("dim");
        state.cy.nodes().addClass("dim");
        path.forEach((n, i) => {
          const el = state.cy.getElementById(n);
          if (el.length) el.removeClass("dim").addClass(i === path.length - 1 ? "root" : "path");
          if (i < path.length - 1) {
            const e = state.cy.getElementById(`${n}->${path[i + 1]}`);
            if (e.length) e.removeClass("dim").addClass("pathEdge");
          }
        });
      };
    } else if (s.node === "remember") {
      s.apply = () => { flashMemoryChip(); };
    } else if (s.node === "report") {
      s.apply = () => {};
    }
  });
  void byNode; void iid;
  return steps;
}

function flashMemoryChip() {
  const chips = document.querySelectorAll("#statChips .stat-chip.memory");
  if (!chips.length) return;
  const chip = chips[0];
  chip.style.transition = "box-shadow .4s";
  chip.style.boxShadow = "0 0 24px rgba(52,211,153,.8)";
  setTimeout(() => (chip.style.boxShadow = "none"), 900);
}

function showPhase(step, idx, total) {
  $("phaseMsg").textContent = `[${idx + 1}/${total}] ${step.node}: ${step.message}`;
  const cyph = PHASE_CYPHER(state.current)[step.node];
  if (cyph) $("cypherBox").textContent = cyph;
  $("playLabel").textContent = `${step.node} · step ${idx + 1}/${total}`;
}

function playStepAt(idx) {
  const p = state.playback;
  if (idx >= p.steps.length) { stopPlayback(); $("playLabel").textContent = "done"; return; }
  p.idx = idx;
  const step = p.steps[idx];
  try { step.apply(); } catch (e) { console.warn(e); }
  showPhase(step, idx, p.steps.length);
  if (step.node === "verify") renderVerdict(state.run);
}

function play() {
  const p = state.playback;
  if (!p.steps.length) { toast("Run the agent first — there is no trace to play.", "err"); return; }
  if (p.playing) return;
  p.playing = true;
  if (p.idx >= p.steps.length - 1) p.idx = -1;
  const tick = () => {
    if (!p.playing) return;
    playStepAt(p.idx + 1);
    if (p.idx >= p.steps.length - 1) { p.playing = false; $("playLabel").textContent = "done"; return; }
    p.timer = setTimeout(tick, 1400);
  };
  tick();
}

function pause() {
  state.playback.playing = false;
  clearTimeout(state.playback.timer);
  $("playLabel").textContent = "paused";
}

function stopPlayback() {
  pause();
  state.playback.idx = -1;
  state.playback.steps = [];
  $("playLabel").textContent = "idle";
}

function stepForward() {
  const p = state.playback;
  if (!p.steps.length) { toast("Run the agent first.", "err"); return; }
  pause();
  playStepAt(Math.min(p.idx + 1, p.steps.length - 1));
}

/* ---------------- agent run ---------------- */
async function runAgent() {
  const btn = $("runAgent");
  btn.disabled = true;
  $("phaseMsg").textContent = "agent thinking... (triage → localize → correlate → verify → remember → report)";
  try {
    const run = await api(`/api/agent/run/${state.current}`, { method: "POST" });
    state.run = run;
    state.world.counts = run.counts;
    renderStatChips();
    if (state.world.counts.cases >= 0) $("statChips").innerHTML = $("statChips").innerHTML; // refresh done above
    state.playback.steps = buildPlaybackSteps(run);
    state.playback.idx = -1;
    play();
    renderVerdict(run);
    toast(`Run ${run.run_id} complete in ${run.elapsed_s.toFixed(2)}s — audit trail written to the store`, "ok");
  } catch (e) {
    $("phaseMsg").textContent = "";
    toast(`Agent run failed: ${e.message}`, "err");
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- node panel ---------------- */
async function ensureCases() {
  if (state.cases.length) return;
  const data = await api("/api/cases");
  state.cases = data.cases;
}

async function openNodePanel(name) {
  await ensureCases();
  const svc = state.graph.services.find((s) => s.name === name);
  if (!svc) return;
  $("npName").textContent = name;
  $("npKind").textContent = svc.kind;
  $("npTeam").textContent = svc.team;
  $("npTier").textContent = svc.tier;
  $("npSlo").textContent = `${svc.slo_p99_ms} ms`;
  const alerts = (state.detail.alerts || []).filter((a) => a.service === name);
  $("npAlerts").innerHTML = alerts.length
    ? alerts.slice(0, 6).map((a) =>
        `<div class="np-item ${a.severity === "critical" ? "crit" : ""}"><span class="t">${esc(a.ts)} · ${esc(a.metric)} ${esc(a.value)}</span><br>${esc(a.message)}</div>`).join("")
    : '<span class="muted small">none in this incident</span>';
  const deploys = (state.detail.deploys || []).filter((d) => d.service === name);
  $("npDeploys").innerHTML = deploys.length
    ? deploys.slice(0, 6).map((d) =>
        `<div class="np-item"><span class="t">${esc(d.ts)} · ${esc(d.change_type)}</span><br><b>${esc(d.change_id)}</b> — ${esc(d.description)}</div>`).join("")
    : '<span class="muted small">no deploys in the incident window</span>';
  const logs = (state.detail.error_logs || []).filter((l) => l.service === name);
  $("npLogs").innerHTML = logs.length
    ? logs.slice(0, 5).map((l) => `<div class="np-item err"><span class="t">${esc(l.ts)}</span><br>${esc(l.message)}</div>`).join("")
    : '<span class="muted small">no error lines</span>';
  const cases = state.cases.filter((c) => c.service === name);
  $("npCases").innerHTML = cases.length
    ? cases.slice(0, 6).map((c) =>
        `<div class="np-item case"><b>${esc(c.incident_id)}</b> → blamed via ${esc(c.change_id || "N/A")} (conf ${Math.round((c.confidence || 0) * 100)}%)</div>`).join("")
    : '<span class="muted small">no memory cases blame this service</span>';
  $("nodePanel").classList.remove("hidden");
}

/* ---------------- ingest tab ---------------- */
let ingestFmt = "pagerduty";
let samples = null;

async function ensureSamples() {
  if (samples) return;
  samples = (await api("/api/ingest/samples")).samples;
  $("payloadBox").value = JSON.stringify(samples[ingestFmt], null, 2);
}

function wireIngest() {
  $("fmtRow").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-fmt]");
    if (!b) return;
    document.querySelectorAll("#fmtRow .fmt").forEach((x) => x.classList.toggle("active", x === b));
    ingestFmt = b.dataset.fmt;
    await ensureSamples();
    $("payloadBox").value = JSON.stringify(samples[ingestFmt], null, 2);
  });
  document.querySelector('#fmtRow [data-fmt="pagerduty"]').classList.add("active");
  $("sendWebhook").addEventListener("click", sendWebhook);
  document.querySelectorAll(".btn.sim").forEach((b) =>
    b.addEventListener("click", () => simulate(b.dataset.sim)));
}

async function sendWebhook() {
  let payload;
  try { payload = JSON.parse($("payloadBox").value); }
  catch (e) { toast(`Invalid JSON: ${e.message}`, "err"); return; }
  await ingestCall("/api/ingest/webhook", { payload });
}

async function simulate(kind) {
  await ingestCall(`/api/ingest/simulate/${kind}`, null, "POST");
}

async function ingestCall(url, body) {
  $("sendWebhook") && ($("sendWebhook").disabled = true);
  $("ingestResult").innerHTML = '<span class="muted">ingesting...</span>';
  try {
    const res = await api(url, { method: "POST", body: body ? JSON.stringify(body) : undefined });
    renderIngestResponse(res);
    // Refresh store/graph state first, but never let a secondary refresh
    // failure hide the successful ingest or skip the ingested-incidents list.
    try {
      state.world = await api("/api/world");
      renderStatChips();
    } catch (e) { console.warn("world refresh failed after ingest", e); }
    try { await loadIncidents(); }
    catch (e) { console.warn("incident list refresh failed after ingest", e); }
    await refreshIngestedList();
    toast(`Ingested ${res.incident_id} - ${res.verdict ? "agent verdict ready" : "stored"}`, "ok");
    return res;
  } catch (e) {
    $("ingestResult").innerHTML = `<span class="muted">failed: ${esc(e.message)}</span>`;
    toast(`Webhook failed: ${e.message}`, "err");
  } finally {
    $("sendWebhook") && ($("sendWebhook").disabled = false);
  }
}

function renderIngestResponse(res) {
  const v = res.verdict;
  let html = `
    <div class="verdict-card">
      <h4>Ingested → ${esc(res.source_format)}</h4>
      <div><b>${esc(res.incident_id)}</b> — ${esc(res.title || "")} <span class="badge ${esc(res.severity)}">${esc(res.severity)}</span></div>
      <div class="muted small">${res.ingested.n_alerts} alert node(s) written · ${res.ingested.new_deploys.length} new deploy(s) · onset ${esc(res.onset_ts)}</div>
    </div>`;
  if (v && v.root_cause_service) {
    html += `
    <div class="verdict-card">
      <h4>Auto-diagnosis (run ${esc(res.run_id)})</h4>
      <div class="path-chips">${(v.evidence_path || []).map((n, i, arr) =>
        `<span class="path-chip${i === arr.length - 1 ? " root" : ""}">${esc(n)}</span>${i < arr.length - 1 ? '<span class="path-chip arrow">→</span>' : ""}`).join("")}</div>
      <div class="reasoning">${esc(v.reasoning || "")}</div>
    </div>`;
  }
  html += `
    <div class="row-gap">
      <button class="btn primary" id="openInGraph">◉ Open in Graph</button>
      <button class="btn" id="openInTrace">☰ View audit trail</button>
    </div>`;
  $("ingestResult").innerHTML = html;
  $("openInGraph").addEventListener("click", async () => {
    document.querySelector('#tabs [data-tab="graph"]').click();
    await selectIncident(res.incident_id);
    if (res.trace) {
      state.run = res;
      state.playback.steps = buildPlaybackSteps(res);
      state.playback.idx = -1;
      play();
    }
  });
  $("openInTrace").addEventListener("click", () => {
    document.querySelector('#tabs [data-tab="trace"]').click();
    $("traceIncidentSelect").value = res.incident_id;
    refreshTraceRuns();
  });
}

async function refreshIngestedList() {
  const data = await api("/api/incidents");
  const live = data.incidents.filter((i) => i.source);
  $("ingestedCount").textContent = live.length;
  $("ingestedList").innerHTML = live.length
    ? live.map((i) => `
        <div class="list-item" data-iid="${esc(i.incident_id)}">
          <span class="id">${esc(i.incident_id)}</span>
          <span class="meta">${esc(i.title || "")} - ${esc(i.source)}</span>
          <span class="badge ${esc(i.severity || "medium")}">${esc(i.severity || "medium")}</span>
        </div>`).join("")
    : '<span class="muted small">nothing ingested yet - fire a webhook on the left</span>';
  $("ingestedList").onclick = async (e) => {
    const item = e.target.closest("[data-iid]");
    if (!item) return;
    document.querySelector('#tabs [data-tab="graph"]').click();
    await selectIncident(item.dataset.iid);
  };
}

/* ---------------- trace tab ---------------- */
async function refreshTraceIncidents() {
  const data = await api("/api/incidents");
  const withRuns = data.incidents.filter((i) => i.analyzed || i.source);
  $("traceIncidentSelect").innerHTML = withRuns.map((i) =>
    `<option value="${esc(i.incident_id)}">${esc(i.incident_id)}</option>`).join("")
    || '<option>— no runs yet —</option>';
  if (state.current) $("traceIncidentSelect").value = state.current;
  $("traceIncidentSelect").onchange = () => refreshTraceRuns();
  refreshTraceRuns();
}

async function refreshTraceRuns() {
  const iid = $("traceIncidentSelect").value;
  if (!iid || iid.startsWith("—")) return;
  const detail = await api(`/api/incident/${iid}`);
  const runs = detail.runs || [];
  $("runList").innerHTML = runs.length
    ? runs.map((r) => `
        <div class="list-item" data-run="${esc(r.run_id)}">
          <span class="id">${esc(r.run_id)}</span>
          <span class="meta">${esc(r.brain)} · ${esc(r.trigger)} · conf ${Math.round((r.confidence || 0) * 100)}%</span>
          <span class="badge ${r.verdict_service ? "live" : "low"}">${esc(r.verdict_service || "?")}</span>
        </div>`).join("")
    : '<span class="muted small">no audit runs for this incident yet</span>';
  $("runList").onclick = async (e) => {
    const item = e.target.closest("[data-run]");
    if (item) await showRun(item.dataset.run);
  };
  if (runs.length) await showRun(runs[0].run_id);
  else {
    $("traceTimeline").innerHTML = '<span class="muted">no runs — run the agent on the Graph tab</span>';
    $("traceVerdict").textContent = "";
    $("tracePath").innerHTML = "";
    $("traceReasoning").textContent = "";
  }
}

async function showRun(runId) {
  const data = await api(`/api/run/${runId}`);
  const run = data.run;
  const badge = (node) => `<span class="tl-dot c-${esc(node)}">${esc(node[0].toUpperCase())}</span>`;
  $("traceVerdict").className = `verdict ${run.incident_id && run.verdict_service ? "live" : ""}`;
  $("traceVerdict").innerHTML =
    `<b>${esc(run.run_id)}</b> · brain ${esc(run.brain)} · trigger ${esc(run.trigger)} · ${run.elapsed_s}s<br>` +
    `verdict: <b>${esc(run.verdict_service || "?")}</b> via ${esc(run.verdict_change_id || "N/A")} (conf ${Math.round((run.confidence || 0) * 100)}%)`;
  const path = run.evidence_path || [];
  $("tracePath").innerHTML = path.map((n, i) =>
    `<span class="path-chip${i === path.length - 1 ? " root" : ""}">${esc(n)}</span>${i < path.length - 1 ? '<span class="path-chip arrow">→</span>' : ""}`).join("");
  $("traceReasoning").textContent = run.reasoning || "";
  $("traceTimeline").innerHTML = (run.steps || []).map((s) => `
    <div class="tl-step">
      ${badge(s.node)}
      <div class="tl-node">${esc(s.node)}</div>
      <div class="tl-msg">${esc(s.message)}</div>
      ${(s.tool_calls || []).length ? `<div class="tl-tools">${s.tool_calls.map((t) => `<span class="tl-tool">${esc(t)}</span>`).join("")}</div>` : ""}
      <details><summary>detail JSON</summary><pre>${esc(JSON.stringify(s.detail || {}, null, 2))}</pre></details>
    </div>`).join("");
  $("traceCypher").textContent =
    `MATCH (t:TraceStep)-[:STEP_IN]->(r:Run {run_id:'${runId}'}) RETURN t.idx, t.node, t.message ORDER BY t.idx`;
}

/* ---------------- eval tab ---------------- */
async function runEval() {
  const btn = $("evalRun");
  btn.disabled = true;
  const st = $("evalStatus");
  st.classList.remove("hidden");
  try {
    const { job_id } = await api("/api/eval/run", { method: "POST" });
    st.textContent = "eval job started...";
    for (;;) {
      await new Promise((r) => setTimeout(r, 900));
      const s = await api(`/api/eval/status/${job_id}`);
      st.textContent = `${s.phase} (${s.status})`;
      if (s.status !== "running") {
        if (s.status === "done") {
          toast("Eval complete — memory rebuilt warm", "ok");
          st.textContent = "eval complete · memory warm again";
        } else {
          toast(`Eval failed: ${s.error}`, "err");
          st.textContent = `eval failed: ${s.error}`;
        }
        break;
      }
    }
    await loadEvalResults();
  } catch (e) {
    toast(`Eval failed: ${e.message}`, "err");
  } finally {
    btn.disabled = false;
  }
}

function bar(label, frac, color) {
  return `<div class="bar-row"><div class="lbl">${esc(label)}</div>
    <div class="bar-track"><div class="bar-fill" style="width:${Math.round(frac * 100)}%;background:${color}"></div></div>
    <div class="val">${Math.round(frac * 100)}%</div></div>`;
}

async function loadEvalResults() {
  const { results } = await api("/api/eval/results");
  const body = $("evalBody");
  const bars = $("evalBars");
  if (!results.length) {
    body.innerHTML = '<tr><td colspan="6" class="muted">no saved eval runs yet — click “Run full eval”</td></tr>';
    bars.innerHTML = "";
    $("evalRowsBody").innerHTML = "";
    return;
  }
  body.innerHTML = results.map(({ file, summary }) => {
    const tag = file.replace("eval_", "").replace(".json", "");
    const meanSteps = Number(summary.mean_steps ?? summary.mean_tool_calls ?? 0);
    return `<tr><td><span class="tag">${esc(tag)}</span>${esc(summary.predictor)}</td><td>${summary.n}</td>
      <td><b>${Math.round(summary.service_accuracy * 100)}%</b></td>
      <td>${Math.round(summary.change_accuracy * 100)}%</td>
      <td>${meanSteps.toFixed(1)}</td><td>${summary.mean_seconds.toFixed(2)}</td></tr>`;
  }).join("");
  const colored = ["#22d3ee", "#8b5cf6", "#f85560"];
  bars.innerHTML = results.map(({ summary }, i) =>
    bar(`${summary.predictor} · service acc`, summary.service_accuracy, colored[i % colored.length])).join("");
  const warm = results.find((r) => r.file.includes("warm")) || results[0];
  $("evalRowsBody").innerHTML = (warm.summary.rows || []).map((r) => `
    <tr><td>${esc(r.incident_id)}</td><td>${esc(r.predicted_service)}</td>
    <td>${esc(r.ground_truth_service)}</td><td>${r.change_correct ? "OK matched" : "✗"}</td>
    <td class="${r.service_correct ? "ok" : "miss"}">${r.service_correct ? "OK" : "✗"}</td></tr>`).join("");
}

function wireSplitter() {
  const wrap = document.querySelector(".graph-wrap");
  const splitter = $("graphSplitter");
  if (!wrap || !splitter) return;

  let dragging = false;
  const onMove = (clientX) => {
    const rect = wrap.getBoundingClientRect();
    const styles = getComputedStyle(wrap);
    const padR = parseFloat(styles.paddingRight) || 0;
    const padL = parseFloat(styles.paddingLeft) || 0;
    const splitterW = splitter.getBoundingClientRect().width || 10;
    const minSide = 260;
    const minGraph = 280;
    const total = rect.width - padL - padR - splitterW;
    let side = rect.right - padR - clientX - splitterW / 2;
    side = Math.max(minSide, Math.min(side, total - minGraph));
    wrap.style.setProperty("--side-w", `${Math.round(side)}px`);
    if (state.cy) state.cy.resize();
  };

  const stop = (e) => {
    if (!dragging) return;
    dragging = false;
    wrap.classList.remove("resizing");
    splitter.classList.remove("dragging");
    if (splitter.releasePointerCapture && e?.pointerId != null) {
      try { splitter.releasePointerCapture(e.pointerId); } catch {}
    }
    if (state.cy) state.cy.resize();
  };

  splitter.addEventListener("pointerdown", (e) => {
    if (window.matchMedia("(max-width: 900px)").matches) return;
    dragging = true;
    wrap.classList.add("resizing");
    splitter.classList.add("dragging");
    splitter.setPointerCapture?.(e.pointerId);
    onMove(e.clientX);
    e.preventDefault();
  });
  splitter.addEventListener("pointermove", (e) => { if (dragging) onMove(e.clientX); });
  splitter.addEventListener("pointerup", stop);
  splitter.addEventListener("pointercancel", stop);
}

/* ---------------- wiring ---------------- */
async function init() {
  wireTabs();
  wireSplitter();
  wireIngest();
  await ensureSamples().catch(() => {});
  $("incidentSelect").addEventListener("change", (e) => selectIncident(e.target.value));
  $("runAgent").addEventListener("click", runAgent);
  $("resetMemory").addEventListener("click", async () => {
    if (!confirm("Clear all learned Case nodes from Relate memory?")) return;
    try {
      const r = await api("/api/agent/reset-memory", { method: "POST" });
      state.world.counts = r.counts;
      state.cases = [];
      renderStatChips();
      toast(`Memory cleared — ${r.removed_cases} case(s) removed`, "ok");
    } catch (e) { toast(e.message, "err"); }
  });
  $("playBtn").addEventListener("click", play);
  $("pauseBtn").addEventListener("click", pause);
  $("stepBtn").addEventListener("click", stepForward);
  $("nodePanelClose").addEventListener("click", () => $("nodePanel").classList.add("hidden"));
  $("evalRun").addEventListener("click", runEval);
  try {
    await loadWorld();
    await loadGraph();
    await loadIncidents();
    await refreshIngestedList();
    applyAlertHighlights();
  } catch (e) {
    toast(`Failed to load: ${e.message}`, "err");
  }
}

window.addEventListener("resize", () => state.cy && state.cy.resize());
init();

/* ---------------- Feedback (Confirm / Override) ---------------- */
async function sendFeedback(confirmed) {
  const iid = state.current;
  if (!iid) return;
  let corrected = "";
  if (!confirmed) {
    corrected = prompt("Enter the true root-cause service name (e.g. payments-svc):", "");
    if (!corrected || !corrected.trim()) return;
  }
  try {
    const r = await api(`/api/feedback/${encodeURIComponent(iid)}`, {
      method: "POST",
      body: JSON.stringify({ confirmed, corrected_service: corrected.trim(), note: confirmed ? "Confirmed in UI" : "Overridden in UI" }),
    });
    state.world.counts = r.counts;
    renderStatChips();
    toast(confirmed ? `Confirmed verdict for ${iid} in Case memory` : `Updated ${iid} memory -> ${corrected.trim()}`, "ok");
  } catch (e) { toast(e.message, "err"); }
}

/* ---------------- Engineering Importers (OTel / Compose / GitHub) ---------------- */
let _importSamples = null;
let _activeImportKind = "otel";
async function loadImportSample(kind) {
  _activeImportKind = kind;
  if (!_importSamples) {
    const r = await api("/api/import/samples");
    _importSamples = r.samples || {};
  }
  const sample = _importSamples[kind];
  $("importBox").value = typeof sample === "string" ? sample : JSON.stringify(sample, null, 2);
}

async function runImport() {
  const raw = $("importBox").value.trim();
  if (!raw) return toast("Paste a payload or pick a sample first", "err");
  let payload = raw;
  if (_activeImportKind !== "compose" || raw.startsWith("{")) {
    try { payload = JSON.parse(raw); } catch (e) { return toast(`Invalid JSON: ${e.message}`, "err"); }
  }
  try {
    const r = await api(`/api/import/${_activeImportKind}?auto_diagnose=true`, {
      method: "POST",
      body: JSON.stringify({ payload }),
    });
    state.world.counts = r.counts;
    renderStatChips();
    await loadGraph();
    if (r.incident_id) await loadIncidents();
    await refreshIngestedList();
    $("importResult").innerHTML = `<pre>${esc(JSON.stringify(r, null, 2))}</pre>`;
    toast(`Imported ${_activeImportKind} into Relate store`, "ok");
  } catch (e) { toast(e.message, "err"); }
}

/* ---------------- Live Cypher Explorer ---------------- */
async function runCypher() {
  const q = $("cypherInput").value.trim();
  if (!q) return;
  try {
    const r = await api("/api/cypher", { method: "POST", body: JSON.stringify({ query: q }) });
    $("cypherMeta").textContent = `${r.count} row(s)${r.truncated ? " (truncated to 100)" : ""}`;
    if (!r.rows.length) {
      $("cypherHead").innerHTML = "";
      $("cypherBody").innerHTML = '<tr><td class="muted">0 rows returned</td></tr>';
      return;
    }
    $("cypherHead").innerHTML = `<tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
    $("cypherBody").innerHTML = r.rows.map((row) =>
      `<tr>${r.columns.map((c) => `<td>${esc(typeof row[c] === "object" ? JSON.stringify(row[c]) : String(row[c] ?? ""))}</td>`).join("")}</tr>`
    ).join("");
  } catch (e) {
    $("cypherMeta").textContent = `Error: ${e.message}`;
    toast(e.message, "err");
  }
}

/* ---------------- 60s Judge Tour ---------------- */
let _tourIdx = -1;
const TOUR_ACTS = [
  {
    label: "ACT 1/5 · ALERT STORM",
    text: "INC-0001: checkout-svc & api-gateway are paging critical. Alerts fire on upstream victims — keyword RAG guesses the loudest victim (27% acc).",
    run: async () => {
      document.querySelector('#tabs button[data-tab="graph"]').click();
      await selectIncident("INC-0001");
    },
  },
  {
    label: "ACT 2/5 · GRAPH WALK RCA",
    text: "Running the LangGraph RCA agent: it walks (:Service)-[:CALLS]->(:Service) downstream, finds HikariCP config change on payments-svc, and writes a Case node.",
    run: async () => { await runAgent(); },
  },
  {
    label: "ACT 3/5 · AUDIT TRAIL",
    text: "Every phase is persisted in the SAME .rl file as (:TraceStep)-[:STEP_IN]->(:Run) + evidence edges so on-calls can verify before rolling back.",
    run: async () => { document.querySelector('#tabs button[data-tab="trace"]').click(); },
  },
  {
    label: "ACT 4/5 · LIVE INGEST & OTEL",
    text: "Simulating a live PagerDuty / OTel storm: webhooks write directly into the Relate graph and auto-diagnose on arrival.",
    run: async () => {
      document.querySelector('#tabs button[data-tab="ingest"]').click();
      await loadImportSample("otel");
    },
  },
  {
    label: "ACT 5/5 · COLD VS WARM PROOF",
    text: "Eval proof: Naive RAG (25%) vs Cold Graph Agent (83%) vs Warm Case-Memory Agent (100%). Try live Cypher in the Cypher tab!",
    run: async () => {
      document.querySelector('#tabs button[data-tab="eval"]').click();
      await loadEvalResults();
    },
  },
];

async function advanceTour(step) {
  _tourIdx = step;
  if (_tourIdx >= TOUR_ACTS.length) {
    $("tourBanner").classList.add("hidden");
    _tourIdx = -1;
    return;
  }
  const act = TOUR_ACTS[_tourIdx];
  $("tourBanner").classList.remove("hidden");
  $("tourStepLabel").textContent = act.label;
  $("tourText").textContent = act.text;
  $("tourNext").textContent = _tourIdx === TOUR_ACTS.length - 1 ? "Finish OK" : "Next →";
  await act.run();
}

function wireUpgrades() {
  $("confirmVerdictBtn")?.addEventListener("click", () => sendFeedback(true));
  $("correctVerdictBtn")?.addEventListener("click", () => sendFeedback(false));
  document.querySelectorAll("#impRow button").forEach((b) =>
    b.addEventListener("click", () => loadImportSample(b.dataset.imp))
  );
  $("runImportBtn")?.addEventListener("click", runImport);
  document.querySelectorAll("#cypherPresets button").forEach((b) =>
    b.addEventListener("click", () => { $("cypherInput").value = b.dataset.q; runCypher(); })
  );
  $("runCypherBtn")?.addEventListener("click", runCypher);
  $("judgeTourBtn")?.addEventListener("click", () => advanceTour(0));
  $("tourNext")?.addEventListener("click", () => advanceTour(_tourIdx + 1));
  $("tourStop")?.addEventListener("click", () => { $("tourBanner").classList.add("hidden"); _tourIdx = -1; });
  loadImportSample("otel").catch(() => {});
}
wireUpgrades();

/* ---------------- Playback back/fit, Cypher click, Postmortem ---------------- */
function stepBack() {
  const p = state.playback;
  if (!p.steps.length) { toast("Run the agent first — there is no trace to step.", "err"); return; }
  pause();
  playStepAt(Math.max(0, p.idx - 1));
}

function fitGraph() {
  if (!state.cy) return;
  state.cy.resize();
  state.cy.fit(state.cy.elements(), 36);
}

$("prevBtn")?.addEventListener("click", stepBack);
$("fitBtn")?.addEventListener("click", fitGraph);

$("cypherBox")?.addEventListener("click", () => {
  const q = $("cypherBox").textContent.trim();
  if (!q) return;
  document.querySelector('#tabs button[data-tab="cypher"]')?.click();
  $("cypherInput").value = q;
  runCypher();
});

$("viewPostmortemBtn")?.addEventListener("click", () => {
  const md = (state.run && state.run.postmortem_md) || "";
  if (!md) return toast("Run the agent first to generate a postmortem.", "err");
  $("pmContent").textContent = md;
  $("pmModal").classList.remove("hidden");
});
$("closePmBtn")?.addEventListener("click", () => $("pmModal").classList.add("hidden"));
$("copyPmBtn")?.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("pmContent").textContent || "");
    toast("Postmortem Markdown copied", "ok");
  } catch { toast("Copy failed — select text manually", "err"); }
});
