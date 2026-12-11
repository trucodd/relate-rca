/* relate-rca live console \u2014 vanilla JS, no build step.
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
  const json = await res.json();
  return Object.assign(json, { __status: res.status });
}

let verifiedCount = 0;   // human-verified Case confirmations this session (stat bar)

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
    `<div class="stat-chip memory"><span>Memory: Active (${c.cases} cases${verifiedCount ? ` \u00B7 ${verifiedCount} verified` : ""})</span></div>`;
}

async function loadWorld() {
  state.world = await api("/api/world");
  $("brainChip").textContent = `Brain: ${state.world.brain}${state.world.llm_provider ? ":" + state.world.llm_provider : ""} - ${state.world.store_path}`;
  renderStatChips();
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
          "background-color": "#1e293b",
          "border-width": 2, "border-color": "#475569",
          label: "data(id)",
          color: "#94a3b8", "font-size": 10.5, "font-family": "Inter, sans-serif",
          "text-valign": "bottom", "text-margin-y": 7,
          "text-background-color": "#0d121c", "text-background-opacity": 0.72,
          "text-background-padding": "2px",
          "text-background-shape": "roundrectangle",
          underlayOpacity: 0,
        },
      },
      {
        selector: "node.external",
        style: { width: 21, height: 21, "background-color": "#172033", "border-color": "#475569" },
      },
      {
        selector: "node.alerting",
        style: {
          "background-color": "#78350f", "border-color": "#f59e0b", "border-width": 2.6,
          color: "#fde68a", underlayOpacity: 0,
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
          "background-color": "#0e4a6e", "border-width": 2.2, "border-color": "#38bdf8",
          underlayOpacity: 0, color: "#e8eef8",
        },
      },
      {
        selector: "node.root",
        style: {
          width: 32, height: 32, "background-color": "#991b1b", "border-width": 2.6, "border-color": "#ef4444",
          underlayOpacity: 0, color: "#fecaca", "font-weight": 700,
        },
      },
      {
        selector: "node.dim",
        style: { opacity: 0.18, "border-width": 1, underlayOpacity: 0 },
      },
      {
        selector: "edge",
        style: {
          width: 1.1, "line-color": "#2d3a52",
          "target-arrow-color": "#2d3a52", "target-arrow-shape": "none",
          "curve-style": "straight", opacity: 0.65,
        },
      },
      {
        selector: "edge.pathEdge",
        style: {
          width: 2.4, "line-color": "#38bdf8", "target-arrow-color": "#38bdf8",
          "target-arrow-shape": "triangle", "arrow-scale": 0.9,
          "curve-style": "straight", opacity: 1, underlayOpacity: 0,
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
    const live = i.source ? " \u00B7 live" : "";
    const mark = i.showcase ? " \u2605" : "";
    const title = i.title || (i.showcase && !i.source ? "Paging Alert Storm" : "");
    return `<option value="${esc(i.incident_id)}">${esc(i.incident_id)}${mark}${title ? " " + esc(title) : ""}${live}</option>`;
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
  // playback-bar strip shows the representative Cypher query for the current phase
  $("cypherBox").textContent = PHASE_CYPHER(iid).triage;
  $("pmInline")?.classList.add("hidden");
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
    : "unknown \u2014 real-world mode";
  renderVerdict(null);
  $("phaseMsg").textContent = live
    ? "ingested live \u00B7 agent verdict stored on :Run audit node"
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
        blast_radius: run.blast_radius || [],
        remediation: run.remediation || "",
      },
      elapsed_s: run.elapsed_s,
      postmortem_md: run.postmortem_md || "",
      run_id: run.run_id,
    };
    renderVerdict(state.run);
  }
  refreshBlastPreset();
}

function renderVerdict(run) {
  const el = $("incVerdict");
  const fb = $("feedbackActions");
  if (!run || !run.verdict || !run.verdict.root_cause_service) {
    el.className = "verdict hidden";
    el.innerHTML = "";
    if (fb) fb.classList.add("hidden");
    return;
  }
  if (fb) fb.classList.remove("hidden");
  const pmBtn = $("viewPostmortemBtn");
  if (pmBtn) pmBtn.classList.toggle("hidden", !(run && run.postmortem_md));
  const v = run.verdict;
  refreshBlastPreset(v.root_cause_service || null);
  const gt = (state.detail.incident.ground_truth || {}).root_cause_service;
  const conf = Math.round((v.confidence || 0) * 100);
  let statusCls = "live";
  let statusTxt = "ground truth unknown (live incident)";
  if (gt) {
    if (gt === v.root_cause_service) { statusCls = "ok"; statusTxt = "OK \u2014 matches ground truth"; }
    else { statusCls = "bad"; statusTxt = `\u2717 ground truth says ${gt}`; }
  }
  const elapsed = run.elapsed_s != null ? ` \u00B7 completed in ${Number(run.elapsed_s).toFixed(2)}s` : "";
  const blast = (v.blast_radius || []).length
    ? `<div class="v-blast"><span class="v-blast-label">Blast Radius (${v.blast_radius.length} services):</span>${esc(v.blast_radius.join(", "))}</div>`
    : "";
  const rem = v.remediation ? `<div class="v-rem"><b>Remediation:</b> ${esc(v.remediation)}</div>` : "";
  el.className = `verdict ${statusCls}`;
  el.innerHTML = `
    <div class="v-run">${esc(run.run_id)}${esc(elapsed)}</div>
    <div class="v-main">${esc(v.root_cause_service)} via ${esc(v.change_id || "N/A")} (conf ${conf}%)</div>
    <div class="v-status ${statusCls}">${esc(statusTxt)}</div>
    ${blast}${rem}`;
}

/* ---------------- graph visuals ---------------- */
function resetCyVisual() {
  if (!state.cy) return;
  state.cy.elements().removeClass("alerting cand path root dim pathEdge");
  state.cy.edges().removeClass("pathEdge dim");
  state.cy.nodes().removeClass("dim");
}

function applyAlertHighlights() {
  const alerts = (state.detail && state.detail.alerts) || [];
  const alerting = [...new Set(alerts.map((a) => a.service))];
  alerting.forEach((n) => {
    const node = state.cy.getElementById(n);
    if (node.length) node.addClass("alerting");
  });
  return alerting;
}

function applyVerifyHighlights(run) {
  const path = ((run && run.verdict && run.verdict.evidence_path) || []).filter(Boolean);
  const rootSvc = (run && run.verdict && run.verdict.root_cause_service) || null;
  resetCyVisual();
  const alerting = new Set(applyAlertHighlights());
  state.cy.edges().addClass("dim");
  state.cy.nodes().addClass("dim");
  // Keep alerting services visible for context even when off the evidence path.
  alerting.forEach((n) => {
    const el = state.cy.getElementById(n);
    if (el.length) el.removeClass("dim");
  });

  path.forEach((n, i) => {
    const el = state.cy.getElementById(n);
    if (!el.length) return;
    el.removeClass("dim");
    const isRoot = rootSvc ? n === rootSvc : (i === path.length - 1);
    if (isRoot) {
      el.removeClass("alerting path").addClass("root");
    } else if (alerting.has(n)) {
      // Preserve paging-alert (orange) for symptom nodes; don't overwrite with path blue.
      el.removeClass("path root").addClass("alerting");
    } else {
      el.removeClass("root alerting").addClass("path");
    }
    if (i < path.length - 1) {
      const e = state.cy.getElementById(`${n}->${path[i + 1]}`);
      if (e.length) e.removeClass("dim").addClass("pathEdge");
    }
  });

  // If the verdict root is missing from the path, still mark it explicitly.
  if (rootSvc && !path.includes(rootSvc)) {
    const el = state.cy.getElementById(rootSvc);
    if (el.length) el.removeClass("dim path alerting").addClass("root");
  }
}

/* ---------------- playback ---------------- */
const PHASE_CYPHER = (iid) => ({
  triage: `MATCH (i:Incident {incident_id:'${iid}'})-[:HAS_ALERT]->(a:Alert)-[:ON]->(s:Service)\nRETURN s.name AS service, a.severity, a.metric, a.value ORDER BY a.severity`,
  localize: `MATCH (symptom:Service)-[:CALLS*1..3]->(dep:Service)\nWHERE symptom.name IN $alerting_services\nRETURN DISTINCT dep.name AS candidate`,
  correlate: `MATCH (d:Deploy)-[:SHIPPED]->(s:Service)\nWHERE d.ts >= $window_start AND d.ts <= $window_end\nRETURN d.change_id, s.name AS service, d.change_type, d.risk_score ORDER BY d.ts DESC`,
  verify: `MATCH p = shortestPath((symptom:Service)-[:CALLS*1..5]->(root:Service))\nWHERE symptom.name = $symptom AND root.name = $root\nRETURN [n IN nodes(p) | n.name] AS evidence_path`,
  remember: `MATCH (c:Case)-[:BLAMES]->(s:Service)\nRETURN c.incident_id, s.name AS blamed_service, c.confidence, c.human_verified\nORDER BY c.ts DESC LIMIT 10`,
  report: `MATCH (r:Run {incident_id:'${iid}'})-[:HAS_STEP]->(t:TraceStep)\nRETURN r.run_id, r.verdict_service, t.idx, t.node, t.message ORDER BY t.idx`,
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
        const alerting = new Set(((state.detail && state.detail.alerts) || []).map((a) => a.service));
        state.cy.nodes().addClass("dim").removeClass("cand");
        alerting.forEach((n) => { const el = state.cy.getElementById(n); if (el.length) el.removeClass("dim"); });
        cands.forEach((n) => { const el = state.cy.getElementById(n); if (el.length) el.removeClass("dim").addClass("cand"); });
      };
    } else if (s.node === "correlate") {
      s.apply = () => {
        const hyps = run.hypotheses || [];
        const alerting = new Set(((state.detail && state.detail.alerts) || []).map((a) => a.service));
        state.cy.nodes().removeClass("cand").addClass("dim");
        alerting.forEach((n) => { const el = state.cy.getElementById(n); if (el.length) el.removeClass("dim"); });
        hyps.slice(0, 6).forEach((h) => {
          const el = state.cy.getElementById(h.service);
          if (el.length) el.removeClass("dim").addClass("cand");
        });
      };
    } else if (s.node === "verify") {
      s.apply = () => { applyVerifyHighlights(run); };
    } else if (s.node === "remember") {
      s.apply = () => { applyVerifyHighlights(run); flashMemoryChip(); };
    } else if (s.node === "report") {
      s.apply = () => { applyVerifyHighlights(run); };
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
  $("playLabel").textContent = `${step.node} \u00B7 step ${idx + 1}/${total}`;
  $("playLabel").classList.add("live");
  const q = (PHASE_CYPHER(state.current || "") || {})[step.node];
  if (q) $("cypherBox").textContent = q;
}

function playStepAt(idx) {
  const p = state.playback;
  if (idx >= p.steps.length) { stopPlayback(); $("playLabel").textContent = "done"; $("playLabel").classList.remove("live"); return; }
  p.idx = idx;
  const step = p.steps[idx];
  try { step.apply(); } catch (e) { console.warn(e); }
  showPhase(step, idx, p.steps.length);
  if (["verify", "remember", "report"].includes(step.node)) renderVerdict(state.run);
  else renderVerdict(null);
}

function play() {
  const p = state.playback;
  if (!p.steps.length) { toast("Run the agent first \u2014 there is no trace to play.", "err"); return; }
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
  $("playLabel").textContent = "ready \u00B7 6-stage LangGraph";
  $("playLabel").classList.remove("live");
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
  $("phaseMsg").textContent = "agent thinking... (triage \u2192 localize \u2192 correlate \u2192 verify \u2192 remember \u2192 report)";
  try {
    const run = await api(`/api/agent/run/${state.current}`, { method: "POST" });
    state.run = run;
    state.world.counts = run.counts;
    renderStatChips();
    state.playback.steps = buildPlaybackSteps(run);
    state.playback.idx = -1;
    $("pmInline")?.classList.add("hidden");
    renderVerdict(null); // reveal at the verify step during playback
    play();
    toast(`Run ${run.run_id} complete in ${run.elapsed_s.toFixed(2)}s \u2014 audit trail written to the store`, "ok");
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
  refreshBlastPreset(name);
  $("npName").textContent = name;
  $("npKind").textContent = svc.kind;
  $("npTeam").textContent = svc.team;
  $("npTier").textContent = svc.tier;
  $("npSlo").textContent = `${svc.slo_p99_ms} ms`;
  const alerts = ((state.detail && state.detail.alerts) || []).filter((a) => a.service === name);
  $("npAlerts").innerHTML = alerts.length
    ? alerts.slice(0, 6).map((a) =>
        `<div class="np-item ${a.severity === "critical" ? "crit" : ""}"><span class="t">${esc(a.ts)} \u00B7 ${esc(a.metric)} ${esc(a.value)}</span><br>${esc(a.message)}</div>`).join("")
    : '<span class="muted small">none in this incident</span>';
  const deploys = ((state.detail && state.detail.deploys) || []).filter((d) => d.service === name);
  $("npDeploys").innerHTML = deploys.length
    ? deploys.slice(0, 6).map((d) =>
        `<div class="np-item"><span class="t">${esc(d.ts)} \u00B7 ${esc(d.change_type)}</span><br><b>${esc(d.change_id)}</b> \u2014 ${esc(d.description)}</div>`).join("")
    : '<span class="muted small">no deploys in the incident window</span>';
  const logs = ((state.detail && state.detail.error_logs) || []).filter((l) => l.service === name);
  $("npLogs").innerHTML = logs.length
    ? logs.slice(0, 5).map((l) => `<div class="np-item err"><span class="t">${esc(l.ts)}</span><br>${esc(l.message)}</div>`).join("")
    : '<span class="muted small">no error lines</span>';
  const cases = state.cases.filter((c) => c.service === name);
  $("npCases").innerHTML = cases.length
    ? cases.slice(0, 6).map((c) =>
        `<div class="np-item case"><b>${esc(c.incident_id)}</b> \u2192 blamed via ${esc(c.change_id || "N/A")} (conf ${Math.round((c.confidence || 0) * 100)}%)</div>`).join("")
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
  const auto = $("autoDiag")?.checked ? "true" : "false";
  await ingestCall(`/api/ingest/webhook?auto_diagnose=${auto}`, { payload });
}

async function simulate(kind) {
  const auto = $("autoDiag")?.checked ? "true" : "false";
  await ingestCall(`/api/ingest/simulate/${kind}?auto_diagnose=${auto}`);
}

async function ingestCall(url, body) {
  $("sendWebhook") && ($("sendWebhook").disabled = true);
  $("ingestResult").innerHTML = '<span class="muted">ingesting...</span>';
  const t0 = performance.now();
  try {
    const res = await api(url, { method: "POST", body: body ? JSON.stringify(body) : undefined });
    renderIngestResponse(res, (performance.now() - t0) / 1000);
    // Refresh the ingested-incidents list immediately so the counter/list
    // updates even if slower secondary refreshes fail or take long.
    try { await refreshIngestedList(); }
    catch (e) { console.warn("ingested list refresh failed after ingest", e); }
    try {
      state.world = await api("/api/world");
      renderStatChips();
    } catch (e) { console.warn("world refresh failed after ingest", e); }
    try { await loadIncidents(); }
    catch (e) { console.warn("incident list refresh failed after ingest", e); }
    // final sync (loadIncidents may have changed state)
    try { await refreshIngestedList(); } catch {}
    toast(`Ingested ${res.incident_id} - ${res.verdict ? "agent verdict ready" : "stored"}`, "ok");
    return res;
  } catch (e) {
    $("ingestResult").innerHTML = `<span class="muted">failed: ${esc(e.message)}</span>`;
    toast(`Webhook failed: ${e.message}`, "err");
  } finally {
    $("sendWebhook") && ($("sendWebhook").disabled = false);
  }
}

function renderIngestResponse(res, elapsed) {
  const v = res.verdict;
  const st = res.__status ?? 200;
  const secsVal = res.elapsed_s != null ? Number(res.elapsed_s) : elapsed;
  const secs = secsVal != null && !Number.isNaN(secsVal) ? `${secsVal.toFixed(2)}s` : "";
  const diagnosed = !!(v && v.root_cause_service);
  const line1 = diagnosed
    ? `${st} Created \u00B7 Ingested ${esc(res.incident_id)} &amp; auto-diagnosed in ${secs}`
    : `${st} Created \u00B7 Ingested ${esc(res.incident_id)} (stored)`;
  const line2 = diagnosed
    ? `Root Cause: ${esc(v.root_cause_service)} \u00B7 Blast Radius: ${(v.blast_radius || []).length} upstream/downstream nodes`
    : `${res.ingested.n_alerts} alert node(s) written \u00B7 ${res.ingested.new_deploys.length} new deploy(s)`;
  $("ingestResult").innerHTML = `
    <div class="ingest-box">
      <div class="ingest-line1">${line1}</div>
      <div class="ingest-line2">${line2}</div>
      <div class="ingest-dim">${esc(res.source_format)} \u00B7 ${esc(res.severity)} \u00B7 onset ${esc(res.onset_ts)}</div>
      <div class="row-gap ing-actions">
        <button class="btn ghost small-btn" id="openInGraph">Open in Graph</button>
        <button class="btn ghost small-btn" id="openInTrace">View audit trail</button>
      </div>
    </div>`;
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
    || '<option value="">- no runs yet -</option>';
  const pick = (state.current && withRuns.find((i) => i.incident_id === state.current))
    ? state.current
    : (withRuns[withRuns.length - 1] || withRuns[0] || {}).incident_id || "";
  if (pick) $("traceIncidentSelect").value = pick;
  $("traceIncidentSelect").onchange = () => refreshTraceRuns();
  await refreshTraceRuns();
}
async function refreshTraceRuns() {
  const iid = $("traceIncidentSelect").value;
  if (!iid || iid.startsWith("\u2014")) return;
  const detail = await api(`/api/incident/${iid}`);
  const runs = detail.runs || [];
  $("runList").innerHTML = runs.length
    ? runs.map((r) => `
        <div class="list-item" data-run="${esc(r.run_id)}">
          <span class="id">${esc(r.run_id)}</span>
          <span class="meta">${esc(r.brain)} \u00B7 ${esc(r.trigger)} \u00B7 conf ${Math.round((r.confidence || 0) * 100)}%</span>
          <span class="badge ${r.verdict_service ? "live" : "low"}">${esc(r.verdict_service || "?")}</span>
        </div>`).join("")
    : '<span class="muted small">no audit runs for this incident yet</span>';
  $("runList").onclick = async (e) => {
    const item = e.target.closest("[data-run]");
    if (item) await showRun(item.dataset.run);
  };
  if (runs.length) await showRun(runs[0].run_id);
  else {
    $("traceTitle").textContent = "Audit Runs";
    $("traceTimeline").innerHTML = '<span class="muted">no runs \u2014 run the agent on the Graph tab</span>';
    $("traceVerdict").textContent = "";
    $("tracePath").innerHTML = "";
    $("traceReasoning").textContent = "";
  }
}

async function showRun(runId) {
  const data = await api(`/api/run/${runId}`);
  const run = data.run;
  $("traceTitle").textContent =
    `Audit Run: ${run.run_id} (${run.incident_id || "?"}) \u00B7 ${run.elapsed_s}s \u00B7 ${(run.steps || []).length} TraceSteps written to Relate`;
  $("traceVerdict").className = `verdict ${run.incident_id && run.verdict_service ? "live" : ""}`;
  $("traceVerdict").innerHTML =
    `<b>${esc(run.run_id)}</b> \u00B7 brain ${esc(run.brain)} \u00B7 trigger ${esc(run.trigger)} \u00B7 ${run.elapsed_s}s<br>` +
    `verdict: <b>${esc(run.verdict_service || "?")}</b> via ${esc(run.verdict_change_id || "N/A")} (conf ${Math.round((run.confidence || 0) * 100)}%)`;
  const path = run.evidence_path || [];
  $("tracePath").innerHTML = path.map((n, i) =>
    `<span class="path-chip${i === path.length - 1 ? " root" : ""}">${esc(n)}</span>${i < path.length - 1 ? '<span class="path-chip arrow">\u2192</span>' : ""}`).join("");
  $("traceReasoning").textContent = run.reasoning || "";
  const steps = run.steps || [];
  $("traceTimeline").innerHTML = steps.map((s, i) => `
    <div class="tl-step">
      <span class="tl-badge">${i + 1}. ${esc(s.node)}</span>
      ${i === steps.length - 1 && run.elapsed_s != null ? `<span class="tl-time">${Number(run.elapsed_s).toFixed(2)}s</span>` : ""}
      <div class="tl-body">
        <div class="tl-msg">${esc(s.message)}</div>
        ${(s.tool_calls || []).length ? `<div class="tl-tools">${s.tool_calls.map((t) => `<span class="tl-tool">${esc(t)}</span>`).join("")}</div>` : ""}
        <details><summary>detail JSON</summary><pre>${esc(JSON.stringify(s.detail || {}, null, 2))}</pre></details>
      </div>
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
        if (s.status === "done") {
          if (s.message) {
            st.textContent = s.message;
            toast(s.message, "err");
          } else {
            toast("Eval complete - memory rebuilt warm", "ok");
            st.textContent = "eval complete - memory warm again";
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
  const rowsWrap = $("evalRowsWrap");
  if (!results.length) {
    body.innerHTML = '<tr><td colspan="6" class="muted">no saved eval runs yet - click "Run full eval"</td></tr>';
    bars.innerHTML = "";
    $("evalRowsBody").innerHTML = "";
    if (rowsWrap) rowsWrap.classList.add("hidden");
    const evalN = $("evalIncidentCount");
    if (evalN) evalN.textContent = "\u2014";
    $("tkMain").textContent = "Run the eval to compare the graph agent against naive keyword RAG.";
    return;
  }
  if (rowsWrap) rowsWrap.classList.remove("hidden");
  const evalN = $("evalIncidentCount");
  if (evalN) {
    const n = (results.find((r) => (r.summary || {}).n != null) || {}).summary?.n;
    if (n != null) evalN.textContent = String(n);
  }
  const kindOf = (file) => {
    const f = (file || "").toLowerCase();
    return f.includes("warm") ? "warm" : f.includes("cold") ? "cold" : "rag";
  };
  const kindOrder = { rag: 0, cold: 1, warm: 2 };   // video order: baseline, cold, warm
  results.sort((a, b) => (kindOrder[kindOf(a.file)] ?? 3) - (kindOrder[kindOf(b.file)] ?? 3));
  body.innerHTML = results.map(({ file, summary }) => {
    const kind = kindOf(file);
    const name = kind === "warm" ? "Graph Agent (Memory Warm \u00B7 Verified)"
      : kind === "cold" ? "Graph Agent (Memory Cold)"
      : /rag|naive/.test(file.toLowerCase()) ? "Naive Keyword RAG (Baseline)"
      : esc(summary.predictor);
    const meanSteps = Number(summary.mean_steps ?? summary.mean_tool_calls ?? 0);
    return `<tr class="row-${kind}"><td>${name}</td><td>${summary.n}</td>
      <td><b>${(summary.service_accuracy * 100).toFixed(1)}%</b></td>
      <td><b>${(summary.change_accuracy * 100).toFixed(1)}%</b></td>
      <td>${meanSteps.toFixed(1)}</td><td>${Number(summary.mean_seconds).toFixed(2)}s</td></tr>`;
  }).join("");
  const colored = ["#22d3ee", "#8b5cf6", "#f85560"];
  bars.innerHTML = results.map(({ summary }, i) =>
    bar(`${summary.predictor} \u00B7 service acc`, summary.service_accuracy, colored[i % colored.length])).join("");
  const warm = results.find((r) => r.file.includes("warm")) || results[0];
  $("evalRowsBody").innerHTML = (warm.summary.rows || []).map((r) => `
    <tr><td>${esc(r.incident_id)}</td><td>${esc(r.predicted_service)}</td>
    <td>${esc(r.ground_truth_service)}</td><td>${r.change_correct ? "OK matched" : "\u2717"}</td>
    <td class="${r.service_correct ? "ok" : "miss"}">${r.service_correct ? "OK" : "\u2717"}</td></tr>`).join("");
  const rag = results.find((r) => /rag|naive/.test(r.file.toLowerCase()));
  const warmRes = results.find((r) => r.file.toLowerCase().includes("warm"));
  if (rag && warmRes) {
    const diff = ((warmRes.summary.service_accuracy - rag.summary.service_accuracy) * 100).toFixed(1);
    $("tkMain").textContent = `Key Takeaway: Graph topology + human-verified Case memory beats flat RAG by +${diff}% Recall@1`;
  } else {
    $("tkMain").textContent = "Run the eval to compare the graph agent against naive keyword RAG.";
  }
  $("tkSub").textContent = `Every prediction is backed by (:TraceStep)-[:STEP_IN]->(:Run) evidence inside ${state.world?.store_path || "data/incident_world.rl"}.`;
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
      verifiedCount = 0;
      const cb = $("confirmVerdictBtn");
      if (cb) { cb.textContent = "Confirm"; cb.classList.remove("verified"); }
      renderStatChips();
      toast(`Memory cleared \u2014 ${r.removed_cases} case(s) removed`, "ok");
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
    refreshBlastPreset();
    await loadIncidents();
    await refreshIngestedList();
    applyAlertHighlights();
    refreshBlastPreset();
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
    if (confirmed && r.feedback && r.feedback.human_verified) verifiedCount += 1;
    const cb = $("confirmVerdictBtn");
    if (cb) {
      cb.textContent = confirmed ? "Verified \u2713" : "Confirm";
      cb.classList.toggle("verified", !!confirmed);
    }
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
    $("importResult").innerHTML = `<pre class="import-pre">${esc(JSON.stringify(r, null, 2))}</pre>`;
    toast(`Imported ${_activeImportKind} into Relate store`, "ok");
  } catch (e) { toast(e.message, "err"); }
}

/* ---------------- Live Cypher Explorer ---------------- */
function currentFocusService() {
  const v = state.run && state.run.verdict && state.run.verdict.root_cause_service;
  if (v) return v;
  const gt = state.detail && state.detail.incident && ((state.detail.incident.ground_truth || {}).root_cause_service);
  if (gt) return gt;
  const alerts = (state.detail && state.detail.alerts) || [];
  if (alerts[0] && alerts[0].service) return alerts[0].service;
  const services = (state.graph && state.graph.services) || [];
  if (services.length) return services[0].name;
  return "payments-svc";
}
function refreshBlastPreset(name) {
  const btn = $("blastPresetBtn");
  if (!btn) return;
  const svc = name || currentFocusService();
  btn.dataset.q = `MATCH (root:Service {name:'${String(svc).replace(/'/g, "\\'")}'})<-[:CALLS*1..3]-(impacted:Service) RETURN DISTINCT impacted.name AS service, impacted.tier AS tier ORDER BY impacted.name;`;
  btn.textContent = `Blast Radius (${svc})`;
}
async function runCypher() {
  const q = $("cypherInput").value.trim();
  if (!q) return;
  const btn = $("runCypherBtn");
  if (btn) { btn.disabled = true; btn.textContent = "Running..."; }
  $("cypherMeta").textContent = "Running query...";
  $("cypherRows").innerHTML = '<div class="muted small" style="padding:10px 0">Running query...</div>';
  try {
    const t0 = performance.now();
    const r = await api("/api/cypher", { method: "POST", body: JSON.stringify({ query: q }) });
    const ms = (performance.now() - t0).toFixed(1);
    $("cypherMeta").textContent =
      `${r.count} rows returned in ${ms} ms (read-only Relate Cypher)${r.truncated ? " - truncated to 100" : ""}`;
    const n = r.columns.length;
    const grid = n > 1 ? `minmax(150px, 380px) repeat(${n - 1}, minmax(0, 1fr))` : "1fr";
    const header = `<div class="cy-row cy-head" style="grid-template-columns:${grid}">${r.columns.map((c) =>
      `<span>${esc(c)}</span>`).join("")}</div>`;
    $("cypherRows").innerHTML = header + r.rows.map((row) =>
      `<div class="cy-row" style="grid-template-columns:${grid}">${r.columns.map((c, i) =>
        `<span class="${i === 0 ? "cy-val" : "cy-dim"}">${esc(typeof row[c] === "object" ? JSON.stringify(row[c]) : String(row[c] ?? ""))}</span>`).join("")}</div>`
    ).join("");
    // legacy table stays in sync (hidden; kept for compatibility)
    $("cypherHead").innerHTML = `<tr>${r.columns.map((c) => `<th>${esc(c)}</th>`).join("")}</tr>`;
    $("cypherBody").innerHTML = r.rows.map((row) =>
      `<tr>${r.columns.map((c) => `<td>${esc(typeof row[c] === "object" ? JSON.stringify(row[c]) : String(row[c] ?? ""))}</td>`).join("")}</tr>`
    ).join("");
  } catch (e) {
    $("cypherMeta").textContent = `Error: ${e.message}`;
    $("cypherRows").innerHTML = "";
    toast(e.message, "err");
  } finally {
    const btn2 = $("runCypherBtn");
    if (btn2) { btn2.disabled = false; btn2.textContent = "> Run Cypher"; }
  }
}
/* ---------------- 60s Judge Tour ---------------- */
let _tourIdx = -1;
let _tourActs = [];

function fmtPct(v) { return `${Math.round(v * 100)}%`; }
function evalPctMap(results) {
  const m = {};
  for (const r of results || []) {
    const f = (r.file || "").toLowerCase();
    const acc = r.summary && r.summary.service_accuracy;
    if (typeof acc !== "number") continue;
    if (f.includes("warm")) m.warm = fmtPct(acc);
    else if (f.includes("cold")) m.cold = fmtPct(acc);
    else if (/rag|naive/.test(f)) m.rag = fmtPct(acc);
  }
  return m;
}
function pickTourIncident() {
  if (!state.incidents.length) return null;
  return state.incidents.find((i) => i.showcase) || state.incidents[0];
}
async function buildTourActs() {
  const inc = pickTourIncident();
  const iid = inc ? inc.incident_id : null;
  let pct = {};
  try { pct = evalPctMap((await api("/api/eval/results")).results || []); } catch {}
  const rag = pct.rag || "N/A";
  const cold = pct.cold || "N/A";
  const warm = pct.warm || "N/A";
  const impact = inc
    ? `${iid}: ${inc.title || "live incident"} is paging. Alerts fire on upstream victims - keyword RAG guesses the loudest victim (${rag} acc).`
    : "No incidents yet. Use the Ingest tab to simulate a PagerDuty/OTel webhook, then start the tour again.";
  return [
    {
      label: "ACT 1/5 - ALERT STORM",
      text: impact,
      run: async () => {
        document.querySelector('#tabs button[data-tab="graph"]').click();
        if (iid) await selectIncident(iid);
        else { document.querySelector('#tabs button[data-tab="ingest"]').click(); toast("No incidents found - simulate a webhook to create one.", "err"); }
      },
    },
    {
      label: "ACT 2/5 - GRAPH WALK RCA",
      text: "Running the LangGraph RCA agent: it walks (:Service)-[:CALLS]->(:Service) downstream, finds the risky config change, and writes a Case node.",
      run: async () => {
        if (!state.current) { toast("No incident selected - ingest one first.", "err"); return; }
        await runAgent();
      },
    },
    {
      label: "ACT 3/5 - AUDIT TRAIL",
      text: "Every phase is persisted in the SAME .rl file as (:TraceStep)-[:STEP_IN]->(:Run) + evidence edges so on-calls can verify before rolling back.",
      run: async () => {
        document.querySelector('#tabs button[data-tab="trace"]').click();
        if (state.current) {
          await refreshTraceIncidents();
          traceIncidentSelect.value = state.current;
          await refreshTraceRuns();
        }
      },
    },
    {
      label: "ACT 4/5 - LIVE INGEST & OTEL",
      text: "Simulating a live PagerDuty / OTel storm: webhooks write directly into the Relate graph and auto-diagnose on arrival.",
      run: async () => {
        document.querySelector('#tabs button[data-tab="ingest"]').click();
        await loadImportSample("otel").catch(() => {});
      },
    },
    {
      label: "ACT 5/5 - COLD VS WARM PROOF",
      text: (pct.rag || pct.cold || pct.warm)
        ? `Eval proof: Naive RAG (${rag}) vs Cold Graph Agent (${cold}) vs Warm Case-Memory Agent (${warm}). Try live Cypher in the Cypher tab!`
        : "Eval proof: run the Eval tab to compare Naive RAG vs Cold Graph Agent vs Warm Case-Memory Agent. Try live Cypher in the Cypher tab!",
      run: async () => {
        document.querySelector('#tabs button[data-tab="eval"]').click();
        await loadEvalResults();
      },
    },
  ];
}
async function advanceTour(step) {
  _tourIdx = step;
  if (_tourIdx === 0 || !_tourActs.length) {
    try { _tourActs = await buildTourActs(); }
    catch (e) { toast(`Tour setup failed: ${e.message}`, "err"); return; }
  }
  if (_tourIdx >= _tourActs.length) {
    $("tourBanner").classList.add("hidden");
    _tourIdx = -1;
    _tourActs = [];
    return;
  }
  const act = _tourActs[_tourIdx];
  $("tourBanner").classList.remove("hidden");
  $("tourStepLabel").textContent = act.label;
  $("tourText").textContent = act.text;
  $("tourNext").textContent = _tourIdx === _tourActs.length - 1 ? "Finish" : "Next ->";
  try { await act.run(); }
  catch (e) { toast(`Tour step failed: ${e.message}`, "err"); }
}
function wireUpgrades() {
  $("confirmVerdictBtn")?.addEventListener("click", () => sendFeedback(true));
  $("correctVerdictBtn")?.addEventListener("click", () => sendFeedback(false));
  document.querySelectorAll("#impRow button").forEach((b) =>
    b.addEventListener("click", () => loadImportSample(b.dataset.imp))
  );
  $("runImportBtn")?.addEventListener("click", runImport);
  document.querySelectorAll("#cypherPresets button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll("#cypherPresets button").forEach((x) => x.classList.toggle("active", x === b));
      $("cypherInput").value = b.dataset.q;
      runCypher();
    })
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
  if (!p.steps.length) { toast("Run the agent first \u2014 there is no trace to step.", "err"); return; }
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
  $("pmInlineTitle").textContent = `Auto-Generated Postmortem (${state.current || ""})`;
  $("pmInlinePre").textContent = md;
  $("pmInline").classList.remove("hidden");
});
$("pmCopyBtn")?.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("pmInlinePre").textContent || "");
    toast("Postmortem Markdown copied", "ok");
  } catch { toast("Copy failed \u2014 select text manually", "err"); }
});
$("closePmBtn")?.addEventListener("click", () => $("pmModal").classList.add("hidden"));
$("copyPmBtn")?.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("pmContent").textContent || "");
    toast("Postmortem Markdown copied", "ok");
  } catch { toast("Copy failed \u2014 select text manually", "err"); }
});
