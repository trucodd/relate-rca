# relate-rca

**Graph-native Root Cause Analysis on a single embedded [Relate](https://github.com/neo4j/relate) `.rl` file.**  
One file holds the whole incident world *and* the agent's memory — no database server, no infra, no API key required.

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Relate by Neo4j](https://img.shields.io/badge/graph-Relate%20by%20Neo4j-018BFF)](https://github.com/neo4j/relate)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-pytest-0A9EDC?logo=pytest&logoColor=white)](tests)

> **60-second judge check:** jump to [Verify the real-repo store](#60-second-judge-check-no-api-key-no-server).  
> **2-minute demo video:** [Watch on Google Drive](https://drive.google.com/file/d/1iTVFmeXajl0h2BMxfKbA_9trkq9JK6qk/view?usp=sharing)

`relate-rca` is a live incident RCA console that models services, dependencies, deploys, alerts, logs, incidents, agent runs, and learned case memory in the same embedded graph. Instead of blaming the loudest alert, the agent **walks the dependency graph, correlates change windows, verifies evidence, and writes its reasoning back into the graph** as an auditable trail.

---

## Use case

When an incident fires, teams get noisy alerts but not the real cause. `relate-rca` solves graph-shaped root cause analysis: it connects symptoms, service dependencies, recent deploys, logs, and past incidents so an agent can find *what changed* and *how failure propagated*.

The relationships that matter:
- **Service dependencies** (`Service -[:CALLS]-> Service`) to trace blast radius and propagation paths.
- **Change causality** (`Deploy -[:SHIPPED]-> Service`, deploys near incident onset) to correlate suspects.
- **Evidence** (`Incident/Alert/LogLine`, `Run -[:HAS_STEP]-> TraceStep`, `Run -[:BLAMED]/[:EVIDENCE_*]`) to explain the verdict.
- **Memory** (`Case -[:BLAMES]-> Service`) to reuse verified past diagnoses safely.

## How it uses Relate

- **Mode:** Single file (embedded `.rl`).
- **Why this mode:** An RCA investigation should be a portable, self-contained artifact. One embedded Relate file holds the full incident world plus the agent’s runs, evidence trail, and case memory — no DB server, easy to commit/share, and the same store works across CLI, UI, and MCP.
- **What the graph models:** services + `CALLS` dependencies, teams/ownership, deploys, incidents/alerts/logs, ground-truth root causes (benchmark), agent runs/trace steps/evidence edges, and learned `Case` memory (human-verified).

Relate makes the investigation queryable with Cypher (dependency traversal, deploy-window correlation, blast radius, audit trail, memory recall) while keeping the whole system in one portable `.rl` file.

## What it does

- **Graph RCA agent (LangGraph):** `triage -> localize -> correlate -> verify -> remember -> report`. Runs with a deterministic heuristic brain (zero API key) or an optional OpenAI-compatible LLM brain.
- **Auditable evidence trail:** every run is written back as `(:Run)` / `(:TraceStep)` nodes with evidence edges, inspectable in the UI and via read-only Cypher.
- **Live ingest:** normalize webhook-style payloads (PagerDuty / Datadog / generic storm+deploy) into graph nodes and optionally auto-diagnose them.
- **Engineering importers:** import OpenTelemetry traces, Docker Compose topology, or GitHub commit events into the same graph.
- **Real-repo ingestion:** `relate-rca ingest` turns *any* git repo into a standalone `.rl` store (git history + compose topology + optional OTLP trace).
- **Case memory (human-in-the-loop):** solved incidents write `(:Case)` nodes. Confirm/override feedback marks cases as human-verified; only trusted verified memory is used for scoring bonuses (prevents wrong self-diagnoses from poisoning later incidents).
- **Eval harness:** compares naive keyword RAG vs graph agent (cold memory) vs graph agent (warm verified memory) on incidents with stored ground truth.
- **Three surfaces, one core:** CLI for lifecycle/verification, web console for interactive investigation, MCP server for Claude Code / Cursor.

## How it works

### Agent flow

```mermaid
flowchart LR
    A[Alert storm / incident] --> B[Triage]
    B --> C[Localize on graph]
    C --> D[Correlate deploy window]
    D --> E[Verify with logs & path]
    E --> F[Remember as Case]
    F --> G[Report / postmortem]
    C -. recalls .-> M[(Case memory)]
    F -. writes .-> M
    B & C & D & E & F & G -. writes .-> R[(Run + TraceStep evidence)]
```

### What lives in the graph

| Node / edge | Meaning |
| --- | --- |
| `(:Service)-[:CALLS]->(:Service)` | Service dependency / propagation path |
| `(:Team)-[:OWNS]->(:Service)` | Ownership |
| `(:Deploy)-[:SHIPPED]->(:Service)` | Change event (code/config/dependency/migration/infra) |
| `(:Incident)` + `(:Alert)` / `(:LogLine)` | Symptom timeline and evidence |
| `(:Incident)-[:ROOT_CAUSE]->(:Service)` | Ground truth (synthetic benchmark incidents) |
| `(:Run)-[:HAS_STEP]->(:TraceStep)` | Agent execution trace (auditable) |
| `(:Run)-[:BLAMED]->(:Service)` / `[:EVIDENCE_*]` | Agent verdict and evidence links |
| `(:Case)-[:BLAMES]->(:Service)` | Learned memory, optionally human-verified |

## 60-second judge check (no API key, no server)

Two committed Relate stores ship in `data/`:

- `data/incident_world.rl` — synthetic world used for the **scored** eval (36 incidents with ground truth: 30 standard + 6 adversarial silent-regression cases where warm memory matters).
- `data/real_repo.rl` — **real-world proof** built from the actual [open-telemetry/opentelemetry-demo](https://github.com/open-telemetry/opentelemetry-demo) repository. Same schema, same queries, same agent — real data.

| What | Source | Scale in the committed real store |
| --- | --- | --- |
| `(:Service)-[:CALLS]->` topology | layered compose files (`compose.yaml` + `compose.full.yaml` + `compose.observability.yaml` + `compose.agent.yaml`) | 32 services, 69 edges |
| `(:Deploy)-[:SHIPPED]->` history | 25 real git commits; Renovate-style commits (e.g. `update src-quote`) mapped to the matching service | 25 deploys on 11 services |
| `(:Incident)` + alerts + logs | sample OTLP trace (`data/real_repo_otlp_trace.json`) timed 1 minute after the real `src-quote` commit | incident `OTEL-0001` |
| Recorded agent run | verdict + evidence edges (`BLAMED`, `ON_PATH`, `EVIDENCE_*`) | blames `quote`, cites real commit `GH-2a20c644` |

```bash
pip install -e ".[dev]"             # one-time; puts `relate-rca` on your PATH

# 1. instant overview: counts, blast radius, latest REAL deploys, incidents, verdicts
relate-rca inspect --store data/real_repo.rl

# 2. one-shot read-only Cypher: the recorded agent verdict and its evidence
relate-rca query --store data/real_repo.rl \
  --cypher "MATCH (r:Run)-[:BLAMED]->(s:Service) RETURN r.incident_id AS incident, s.name AS blamed, r.verdict_change_id AS change"

# 3. run the agent live on the real incident (writes its evidence trail back into the same file)
relate-rca solve OTEL-0001 --store data/real_repo.rl
```

No pip? The same checks work from a source checkout:

```bash
python scripts/query_store.py --store data/real_repo.rl
python scripts/query_store.py --store data/real_repo.rl \
  --cypher "MATCH (r:Run)-[:BLAMED]->(s:Service) RETURN r.incident_id, s.name, r.verdict_change_id"

# or plain Python - a .rl file IS the database (embedded, no server)
python -c "import relate; db = relate.connect('data/real_repo.rl', read_only=True); print(db.execute('MATCH (s:Service) RETURN count(s) AS n').single()['n'])"
```

**Expected:** the recorded run blames `quote` and correlates real commit `GH-2a20c644` (`fix(deps): update src-quote (#4494)`) as the change in the window; blast-radius queries show real dependents like `otel-collector` and `flagd`.

## Setup and run

### 1. Install

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
# source .venv/bin/activate

pip install -r requirements.txt     # classic path: python scripts/... commands
# or
pip install -e ".[dev]"             # adds the `relate-rca` command to your PATH
```

After `pip install -e ".[dev]"` the whole project is one command (`build / ingest / inspect / query / solve / demo / eval / mirror / mcp / serve`). The `python scripts/...` invocations used throughout this README are the same code paths with the same flags.

### 2. Build the synthetic world

```bash
python scripts/build_world.py --force
# or: relate-rca build --store data/incident_world.rl --force
```

Generates `data/incident_world.rl` (deterministic, seed 42): topology, deploys, alerts, logs, and incidents with ground truth.

### 3. (Optional) Run evaluation

```bash
python scripts/run_eval.py
# or: relate-rca eval --store data/incident_world.rl
```

Results are written to `data/eval_results/`.

### 4. Start the console

```bash
python server/main.py
# or: relate-rca serve --store data/incident_world.rl --port 7860
```

Open http://localhost:3000 by default (or the port you set via `PORT` / `--port`).

## One CLI, one UI, one MCP — same core

`relate-rca` is one codebase with three surfaces, all opening the **same `.rl` store** through the same `rca_agent` core:

| Surface | Job | Why it exists |
| --- | --- | --- |
| **CLI** (`relate-rca ...`) | Data lifecycle + verification: build stores, ingest real repos, inspect, query, solve one incident, eval, mirror | Scriptable, zero-setup, works over SSH/CI; the fastest way for a judge to verify |
| **UI** (`relate-rca serve`) | Interactive investigation: graph view, incident timeline, evidence trail, live ingest, human feedback, Cypher console | Humans diagnose visually during an outage |
| **MCP** (`relate-rca mcp`) | Exposes `diagnose_incident`, `get_blast_radius`, `recall_past_cases`, `query_graph_cypher` over stdio | Claude Code / Cursor can query the incident graph directly |

The surfaces stay connected through the store file itself: `relate-rca solve` writes the same `(:Run)` / `(:TraceStep)` / `(:Case)` nodes the UI reads, and `relate-rca serve` opens whatever store the CLI just built.

### CLI reference

| Command | What it does |
| --- | --- |
| `relate-rca build --store data/incident_world.rl --force` | Generate the synthetic incident world (seed 42, deterministic) |
| `relate-rca ingest --repo <path> --store data/my_repo.rl` | Turn any git repo into a `.rl` store (git + compose + optional OTel) |
| `relate-rca inspect --store data/real_repo.rl` | Read-only overview: counts, blast radius, deploys, incidents, verdicts |
| `relate-rca query --store X --cypher "..."` | Run one read-only Cypher query |
| `relate-rca solve INC-0001 --store X` | Run the agent on one incident: verdict, evidence trail, ground-truth check |
| `relate-rca demo --store X` | 2-minute arc: CHAOS → VILLAIN (RAG) → WARM-UP → HERO (graph agent) → MEMORY → RECEIPT |
| `relate-rca eval --store X [--limit N]` | Score graph agent (cold/warm memory) vs naive RAG |
| `relate-rca mirror` | Load the same world into a Neo4j Aura server |
| `relate-rca mcp --store X` | Start stdio MCP server for editor/agent clients |
| `relate-rca serve --store X --port 7860` | Start the live console UI |

Every subcommand takes `--store`; without it they honor `STORE_PATH`.

## Live console (UI)

The FastAPI + static SPA console (`server/`) gives an interactive investigation view over the same `.rl` store:

- **Graph tab:** service dependency graph (Cytoscape) with incident overlay, playback of the agent trace, incident panel, node drill-down (alerts/deploys/logs/cases for a service).
- **Ingest tab:** paste/simulate PagerDuty, Datadog, or generic storm+deploy webhooks; import OTel / Docker Compose / GitHub payloads; optionally auto-diagnose on arrival.
- **Trace tab:** inspect runs and step-by-step evidence (`TraceStep` messages, verdict, path, reasoning).
- **Eval tab:** run the built-in eval from the UI and compare predictors.
- **Cypher tab:** run read-only Cypher queries with presets (root causes, case memory, audit trace, blast radius, recent deploys).
- **Human feedback:** confirm/override a verdict; confirmed cases become trusted memory.
- **Postmortem:** generated Markdown postmortem for a run.
- **60s Judge Tour:** built-in guided walkthrough button in the top bar.

Run it against the real-repo store:

```bash
relate-rca serve --store data/real_repo.rl
# equivalent: STORE_PATH=data/real_repo.rl python server/main.py
# Windows PowerShell: $env:STORE_PATH="data/real_repo.rl"
```

Open the printed local URL (default http://localhost:3000; or set `--port` / `PORT`), select `OTEL-0001`, run the agent, and watch the evidence trail.

## MCP server (Claude Code / Cursor)

`relate-rca mcp` exposes the same graph over stdio JSON-RPC (MCP):

| Tool | What it does |
| --- | --- |
| `diagnose_incident` | Run the RCA agent on an incident and return verdict + triage |
| `get_blast_radius` | Walk upstream `CALLS*1..3` to list impacted services |
| `recall_past_cases` | Query episodic `Case` memory from the `.rl` store |
| `query_graph_cypher` | Run a read-only Cypher query |

Example (Claude Code MCP config concept):

```json
{
  "mcpServers": {
    "relate-rca": {
      "command": "relate-rca",
      "args": ["mcp", "--store", "data/real_repo.rl"]
    }
  }
}
```

## Build a `.rl` from any repo

```bash
# snapshot ANY git repo - one command; compose file in the repo root is auto-detected
python scripts/ingest_real_repo.py --repo . --service relate-rca --out data/my_repo.rl

# or rebuild the committed judge store from upstream (layered compose files merge in order):
git clone --depth 25 https://github.com/open-telemetry/opentelemetry-demo /tmp/otel-demo
python scripts/ingest_real_repo.py --repo /tmp/otel-demo --service opentelemetry-demo \
    --compose /tmp/otel-demo/compose.yaml /tmp/otel-demo/compose.full.yaml \
              /tmp/otel-demo/compose.observability.yaml /tmp/otel-demo/compose.agent.yaml \
    --otel data/real_repo_otlp_trace.json --incident-ts 2026-12-09T08:59:13Z \
    --out data/real_repo.rl --fresh
```

What each input becomes:

- Git commits → `(:Deploy)-[:SHIPPED]->(:Service)` (`--limit`, default 25; config-like commit messages get `risk=high`).
- Compose files → `(:Service)-[:CALLS]->(:Service)` edges (long-form `depends_on` supported).
- OTLP JSON trace (`--otel`) → runtime call-graph edges + one `(:Incident)` when error spans exist (`--incident-ts` pins onset so deploy-correlation matches history).

Notes: `--fresh` rebuilds the output file from scratch; without it, re-runs MERGE into the existing store (idempotent — deploys dedupe on change id). Non-git directories are skipped with a warning. The sample trace is a synthetic sample; only service names/topology come from the upstream repo. The old footgun (`--repo . --out data/real_repo.rl` from inside relate-rca) is refused with a clear error.

## Use with real data (wire it to your systems)

This project is demoed with committed stores, but the same paths accept real inputs.

### 1) Build a graph from a real repo + OTLP trace (CLI)

```bash
# ingest your repo (git history + compose topology)
relate-rca ingest --repo /path/to/repo --store data/my_system.rl --fresh

# include a real OTLP trace export and pin incident onset to the deploy window
relate-rca ingest --repo /path/to/repo \
  --compose /path/to/docker-compose.yml \
  --otel /path/to/trace.json \
  --incident-ts 2026-12-12T10:00:00Z \
  --store data/my_system.rl --fresh

# then run RCA
relate-rca solve OTEL-0001 --store data/my_system.rl
```

### 2) Send real alert webhooks (PagerDuty / Datadog / generic)

Start the server, then POST a real webhook payload:

```bash
curl -X POST "http://localhost:3000/api/ingest/webhook?source=pagerduty&auto_diagnose=true" \
  -H "Content-Type: application/json" \
  -d '{"payload": { /* your PagerDuty v2 webhook payload */ }}'
```

Supported `source` values: `auto`, `pagerduty`, `datadog`, `generic` (storm+deploy).  
You can also use the UI **Ingest** tab to paste/simulate payloads.

### 3) Import engineering artifacts via API

```bash
# OTLP trace / compose / GitHub commits
curl -X POST "http://localhost:3000/api/import/otel?auto_diagnose=true" \
  -H "Content-Type: application/json" \
  -d '{"payload": { /* OTLP JSON */ }}'
```

Import kinds: `otel`, `compose`, `github`.

### 4) Let your editor/agent query the graph (MCP)

Point Claude Code/Cursor at the same store:

```bash
relate-rca mcp --store data/my_system.rl
```

This exposes `diagnose_incident`, `get_blast_radius`, `recall_past_cases`, and `query_graph_cypher` over stdio MCP.

## Where the data lives

Persistent Relate stores committed in this repo:

- `data/real_repo.rl` — **primary judge-facing store** (real OpenTelemetry Demo topology + real git deploy history + OTLP-derived incident `OTEL-0001`).
- `data/incident_world.rl` — synthetic benchmark world (36 ground-truth incidents for eval).

Other data:
- `data/eval_results/` — committed eval summaries.
- `data/real_repo_otlp_trace.json` — sample OTLP trace used to create the real-repo incident.

The app/CLI use `--store <path>` or `STORE_PATH` to select a store (default: `data/incident_world.rl`).

## Evaluation

The synthetic world includes ground-truth incidents so accuracy is measurable, not vibes.

**Benchmark:** 36 incidents total (30 standard + 6 adversarial silent-regression cases). The adversarial cases are designed so warm, verified memory helps.

**Committed results (`data/eval_results/`):**

| Predictor | n | Service accuracy | Change accuracy | Mean steps | s/incident |
| --- | ---: | ---: | ---: | ---: | ---: |
| `graph-agent(heuristic)` (cold) | 10 | 100.0% | 100.0% | 6.0 | 0.011 |
| `graph-agent(heuristic)` (warm, verified memory) | 10 | 100.0% | 100.0% | 6.0 | 0.019 |
| `naive-rag` | 36 | 22.2% | 0.0% | 0.0 | 0.001 |

Reproduce:

```bash
relate-rca eval --store data/incident_world.rl
# or: python scripts/run_eval.py
```

The eval also simulates the human feedback loop: correct diagnoses are auto-verified into trusted memory; wrong ones remain unverified so they cannot poison later incidents.

## API

The SPA uses same-origin APIs (interactive docs: `/api/docs`).

| Endpoint | Purpose |
| --- | --- |
| `GET /api/world`, `/api/graph`, `/api/incidents` | World summary, topology, incident list |
| `GET /api/incident/{id}` | Incident detail (alerts, logs, deploys, runs, case) |
| `POST /api/agent/run/{incident_id}` | Run the RCA agent |
| `POST /api/agent/reset-memory` | Clear case memory |
| `GET /api/runs`, `/api/run/{run_id}` | Run history and run detail |
| `POST /api/ingest/webhook`, `/api/ingest/simulate/{kind}` | Ingest live payloads (PagerDuty/Datadog/storm) |
| `POST /api/import/{otel\|compose\|github}` | Import engineering artifacts |
| `POST /api/cypher` | Read-only Cypher query |
| `POST /api/eval/run`, `GET /api/eval/results` | Run/read evaluation |
| `POST /api/feedback/{incident_id}` | Confirm/override verdict (human-in-the-loop) |
| `GET /api/health` | Health/readiness |

## LLM mode (optional)

By default the agent runs with the **deterministic heuristic brain** — no API key, no cost, fully reproducible.

To use an OpenAI-compatible chat model:

```bash
export LLM_PROVIDER=openai
export OPENAI_API_KEY=...
export OPENAI_MODEL=gpt-4o-mini   # optional
```

Windows PowerShell:

```powershell
$env:LLM_PROVIDER="openai"
$env:OPENAI_API_KEY="..."
$env:OPENAI_MODEL="gpt-4o-mini"
```

## Docker / deploy

```bash
docker build -t relate-rca .
docker run -p 7860:7860 relate-rca
```

The image builds the world and runs eval during build (see `Dockerfile`). For Render, `render.yaml` deploys the console as a web service; set `STORE_PATH` to choose which committed store it opens (e.g. `data/real_repo.rl` for the judge-facing demo).

## Project layout

```text
server/            FastAPI app + static SPA (live console)
rca_agent/
  agent/           LangGraph RCA agent (heuristic/LLM), prompts, postmortem
  baseline/        naive keyword RAG baseline
  evals/           evaluation harness
  store/           Relate graph access layer
  ingest.py        webhook normalization (PagerDuty/Datadog/generic)
  importers.py     OTel / Docker Compose / GitHub importers
  mcp_server.py    stdio MCP server
  schema.py        domain models
scripts/           build world, ingest real repos, query, demo, eval, mirror
data/              committed .rl stores + eval results
tests/             pytest suite
```

## Notes

- **Embedded store:** Relate is embedded/thread-affine, so the server uses a single store connection on the app event loop.
- **Data provenance:** real OpenTelemetry Demo topology + real git deploy history; reproducible sample OTLP incident; synthetic benchmark includes ground truth for eval; also supports real OTLP/webhooks.

## License

MIT — see [LICENSE](LICENSE).
