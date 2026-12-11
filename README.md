# relate-rca

`relate-rca` is a live incident RCA (root cause analysis) console built around a single embedded [Relate](https://pypi.org/project/relate-db/) graph store (`.rl`). It models a service topology, incidents, alerts, deploys, logs, agent runs, and case memory in the same graph so an agent can walk dependencies, correlate changes, and explain *why* it blamed a root cause.

## What it does

- **Graph RCA agent**: triage -> localize -> correlate -> verify -> remember -> report (LangGraph state machine, with a deterministic heuristic brain for zero-API-key runs).
- **Evidence/audit trail**: each run is written back as `(:Run)` / `(:TraceStep)` nodes with evidence edges, inspectable in the UI and via Cypher.
- **Live ingest**: webhook-style payloads (PagerDuty / Datadog / generic storm+deploy) are normalized into graph nodes and can be auto-diagnosed.
- **Engineering importers**: import OpenTelemetry traces, Docker Compose topology, or GitHub commit events into the same graph.
- **Case memory (human-in-the-loop)**: solved incidents write `Case` nodes. Confirm/override feedback marks cases as human-verified; only trusted verified memory is used for scoring bonuses (prevents wrong self-diagnoses from poisoning later incidents).
- **Eval harness**: compares naive keyword RAG vs graph agent (cold) vs graph agent (warm/verified memory) on incidents with stored ground truth.

## Project layout

```text
server/            FastAPI app + static SPA (live console)
rca_agent/
  agent/           LangGraph RCA agent (heuristic/LLM), prompts, postmortem
  baseline/        naive RAG baseline
  evals/           evaluation harness
  store/           Relate graph access layer
  ingest.py        webhook normalization (PagerDuty/Datadog/generic)
  importers.py     OTel / Docker Compose / GitHub importers
scripts/           build world, run eval, demo helpers
data/              generated world + eval results
tests/             pytest suite
```

## Quick start

### 1. Install

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS/Linux
# source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Build the synthetic world

```bash
python scripts/build_world.py --force
```

This generates the embedded store at `data/incident_world.rl` (topology, deploys, alerts, logs, incidents with ground truth).

### 3. (Optional) Run evaluation

```bash
python scripts/run_eval.py
```

Results are written to `data/eval_results/`.

### 4. Start the console

```bash
python server/main.py
```

Open http://localhost:7860 (or set `PORT`).

## LLM mode (optional)

By default the agent runs with the deterministic heuristic brain (no API key required).

To use an OpenAI-compatible chat model, set:

```bash
export LLM_PROVIDER=openai
export OPENAI_API_KEY=...
export OPENAI_MODEL=gpt-4o-mini   # optional
```

On Windows PowerShell use `$env:NAME="value"`.

## Docker

```bash
docker build -t relate-rca .
docker run -p 7860:7860 relate-rca
```

The image builds the world and runs eval during build (see `Dockerfile`).

## API

The SPA uses same-origin APIs. Key endpoints:

- `GET /api/world`, `GET /api/graph`, `GET /api/incidents`
- `POST /api/agent/run/{incident_id}`
- `POST /api/ingest/webhook`, `POST /api/ingest/simulate/{kind}`
- `POST /api/import/{otel|compose|github}`
- `POST /api/cypher` (read-only)
- `POST /api/eval/run`, `GET /api/eval/results`
- `POST /api/feedback/{incident_id}`

Interactive docs: `/api/docs`.

## Notes

- The Relate store is embedded and thread-affine; the server uses a single store connection on the app event loop.
- Ground truth is stored for synthetic incidents; ingested live incidents have no ground truth (the agent verdict is stored on the run).
- Read-only Cypher blocks write operations.
