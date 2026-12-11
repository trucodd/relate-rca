# relate-rca

`relate-rca` is a live incident RCA (root cause analysis) console built around a single embedded [Relate](https://pypi.org/project/relate-db/) graph store (`.rl`). It models a service topology, incidents, alerts, deploys, logs, agent runs, and case memory in the same graph so an agent can walk dependencies, correlate changes, and explain *why* it blamed a root cause.

## What it does

- **Graph RCA agent**: triage -> localize -> correlate -> verify -> remember -> report (LangGraph state machine, with a deterministic heuristic brain for zero-API-key runs).
- **Evidence/audit trail**: each run is written back as `(:Run)` / `(:TraceStep)` nodes with evidence edges, inspectable in the UI and via Cypher.
- **Live ingest**: webhook-style payloads (PagerDuty / Datadog / generic storm+deploy) are normalized into graph nodes and can be auto-diagnosed.
- **Engineering importers**: import OpenTelemetry traces, Docker Compose topology, or GitHub commit events into the same graph - and `scripts/ingest_real_repo.py` turns ANY git repo into a standalone `.rl` store (see the judge section below).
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
scripts/           build world, run eval, ingest/query real repos, demo, Aura mirror
data/              generated world + real-repo snapshot + eval results
tests/             pytest suite
```

## Quick start

### 1. Install

Either install dependencies and run things with `python scripts/...` (below), or install the
package once and get a single `relate-rca` command for everything:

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

After `pip install -e ".[dev]"` the whole project is one command with nine subcommands
(build / ingest / inspect / query / solve / demo / eval / mirror / serve - see the
command table below). The `python scripts/...` invocations used throughout this README
are the same code paths with the same flags.

### 2. Build the synthetic world

```bash
python scripts/build_world.py --force
# or: relate-rca build --store data/incident_world.rl --force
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
# or: relate-rca serve --store data/incident_world.rl --port 7860
```

Open http://localhost:7860 (or set `PORT`).

## One CLI, one UI, one MCP - the same core, three surfaces

`relate-rca` is one codebase with three ways in, all opening the SAME `.rl` store through
the same `rca_agent` core. They deliberately do NOT duplicate each other:

| surface | job | why it exists |
| --- | --- | --- |
| **CLI** (`relate-rca ...`) | the data lifecycle + verification: build stores, ingest real repos, inspect, query, solve one incident, eval, mirror | scriptable, zero-setup, works over SSH and in CI; this is what a judge can verify in one minute |
| **UI** (`relate-rca serve`) | interactive investigation: click an incident, watch the evidence trail, ingest webhooks, give human-verified feedback | humans diagnose visually during an outage |
| **MCP** (`relate-rca mcp`) | exposes `diagnose_incident` / Cypher tools to Claude Code, Cursor, etc. | your editor becomes another RCA client |

The UI and CLI stay connected through the store file itself: `relate-rca solve` writes the
same `(:Run)` / `(:TraceStep)` / `(:Case)` nodes the UI reads, and `relate-rca serve` opens
whatever store the CLI just built. This mirrors the Neo4j ecosystem itself (one database,
separate `cypher-shell` CLI and Browser UI) - and here both surfaces ship in one package.

### The command set

| relate-rca command | same thing without the package | what it does |
| --- | --- | --- |
| `relate-rca build --store data/incident_world.rl --force` | `python scripts/build_world.py --force` | generate the synthetic incident world (seed 42, deterministic) |
| `relate-rca ingest --repo <path> --store data/my_repo.rl` | `python scripts/ingest_real_repo.py --repo <path> --out ...` | ANY real repo -> standalone `.rl` (git + compose + OTel) |
| `relate-rca inspect --store data/real_repo.rl` | `python scripts/query_store.py --store ...` | read-only overview: counts, blast radius, deploys, incidents, verdicts |
| `relate-rca query --store X --cypher "..."` | `python scripts/query_store.py --store X --cypher "..."` | one-shot read-only Cypher |
| `relate-rca solve INC-0001 --store X` | *(CLI-only - the judge's single-incident command)* | run the agent on one incident: verdict, evidence trail, ground-truth check |
| `relate-rca demo --store X` | `python scripts/demo.py --store X` | the 2-minute arc: CHAOS -> VILLAIN -> WARM-UP -> HERO -> MEMORY -> RECEIPT |
| `relate-rca eval --store X [--limit N]` | `python scripts/run_eval.py --store X` | graph agent (cold/warm memory) vs naive RAG, scored |
| `relate-rca mirror` | `python scripts/mirror_to_aura.py` | load the same world into a Neo4j Aura server |
| `relate-rca mcp --store X` | `python -m rca_agent.mcp_server` | stdio MCP server: `diagnose_incident`, blast radius, past cases, read-only Cypher for Claude Code / Cursor |
| `relate-rca serve --store X --port 7860` | `python server/main.py` | the live console UI against any store |

### Testing any `.rl` store

Every subcommand takes `--store`; without it they honour the `STORE_PATH` environment
variable (the UI server and the agent core read the same variable). To run the whole
project against a different `.rl` - the committed judge store, your own repo ingest,
or any Relate store a colleague sends you:

```bash
# one command at a time
relate-rca solve OTEL-0001 --store data/real_repo.rl
relate-rca demo  --store data/real_repo.rl
relate-rca eval  --store /path/to/other.rl --limit 5

# or set it once for everything, UI included
export STORE_PATH=data/real_repo.rl
relate-rca serve        # the console now opens the real-repo store
```

## Real-repo store - the 60-second judge check

Two committed Relate stores ship in `data/`:

- `data/incident_world.rl` - the synthetic world used for the **scored** eval (36 incidents with ground truth baked in: 30 standard + 6 adversarial silent-regression cases where cold memory fails and warm memory wins).
- `data/real_repo.rl` - the **real-world proof**: built from the actual [open-telemetry/opentelemetry-demo](https://github.com/open-telemetry/opentelemetry-demo) repository. Same schema, same queries, same agent - real data:

| what | source | scale in the committed store |
| --- | --- | --- |
| `(:Service)-[:CALLS]->` topology | the repo's layered compose files (`compose.yaml` + `compose.full.yaml` + `compose.observability.yaml` + `compose.agent.yaml`) | 32 services, 69 edges |
| `(:Deploy)-[:SHIPPED]->` history | 25 real git commits; Renovate-style commits (`update src-quote`) are mapped to the matching service | 25 deploys on 11 services |
| one `(:Incident)` + alerts + logs | sample OTLP trace (`data/real_repo_otlp_trace.json`) dated one minute after the real `src-quote` commit | incident `OTEL-0001` |
| one recorded agent run | verdict + evidence edges (`BLAMED`, `ON_PATH`, `EVIDENCE_*`) | blames `quote`, cites the real commit `GH-2a20c644` |

### Verify it in 60 seconds (no API key, no server)

```bash
pip install -e ".[dev]"             # one-time; puts `relate-rca` on your PATH

# 1. instant overview: counts, blast radius, latest REAL deploys, incidents, recorded verdicts
relate-rca inspect --store data/real_repo.rl

# 2. one-shot Cypher, read-only - here, the recorded agent verdict and its evidence
relate-rca query --store data/real_repo.rl \
  --cypher "MATCH (r:Run)-[:BLAMED]->(s:Service) RETURN r.incident_id AS incident, s.name AS blamed, r.verdict_change_id AS change"

# 3. run the agent live on the real incident (writes its evidence trail back into the same file)
relate-rca solve OTEL-0001 --store data/real_repo.rl
```

No pip? The same three checks work straight from a source checkout:

```bash
python scripts/query_store.py --store data/real_repo.rl
python scripts/query_store.py --store data/real_repo.rl \
  --cypher "MATCH (r:Run)-[:BLAMED]->(s:Service) RETURN r.incident_id, s.name, r.verdict_change_id"

# or plain Python - a .rl file IS the database (embedded, no server)
python -c "import relate; db = relate.connect('data/real_repo.rl', read_only=True); print(db.execute('MATCH (s:Service) RETURN count(s) AS n').single()['n'])"
```

Expected: the recorded run blames `quote` and correlates real commit `GH-2a20c644` (`fix(deps): update src-quote (#4494)`) as the change in the window; the blast-radius query shows real dependents like `otel-collector` and `flagd`.

### Run the agent on the real incident (UI)

```bash
relate-rca serve --store data/real_repo.rl
# equivalent: STORE_PATH=data/real_repo.rl python server/main.py
# Windows PowerShell: $env:STORE_PATH="data/real_repo.rl"
```

Open http://localhost:7860, open incident `OTEL-0001`, run the agent, and watch the evidence trail (triage -> localize -> correlate -> verify) - then inspect the same trail via `POST /api/cypher` (read-only).

### Build a .rl from any repo yourself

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

- git commits -> `(:Deploy)-[:SHIPPED]->(:Service)` nodes (`--limit`, default 25; config-y commit messages get `risk=high`)
- compose files -> `(:Service)-[:CALLS]->(:Service)` edges (long-form `depends_on` entries included)
- OTLP JSON trace (`--otel`) -> runtime call-graph edges + one `(:Incident)` when error spans exist (`--incident-ts` pins its onset so the deploy-correlation window matches history)

Notes: `--fresh` rebuilds the output file from scratch; without it, re-runs MERGE into the existing store (idempotent - deploys dedupe on change id). Non-git directories are skipped with a warning, not an error. The sample trace is clearly a synthetic sample - only the service names and topology come from the upstream repo; a live incident has no ground truth, so the agent verdict (not an accuracy score) is the artifact.

> **Guard:** the old footgun (`--repo . --out data/real_repo.rl` from inside relate-rca, silently merging this repo's history over the judge artifact) is now refused with a clear error. Rebuilding the judge store legitimately - `--repo` pointing at an opentelemetry-demo checkout with `--fresh` - still works.

## Deploying the CLI and the UI

**CLI (the `relate-rca` command):** it is a plain Python console entry point, so deployment
is just packaging:

- **On your machine / a judge's machine:** clone the repo, then `pip install -e ".[dev]"` -
  the command works from any directory; only `serve` and the `scripts/` delegations expect
  the checkout to stay where it is.
- **Single-tool install:** `pipx install -e .` (or `uv tool install -e .`) isolates the
  CLI from your project environments.
- **Publishing to PyPI:** `python -m build` + `twine upload dist/*` - `pyproject.toml`
  already declares the entry point, so users would then just `pip install relate-rca`
  and run `relate-rca` with no clone at all.
- **CI:** the GitHub Actions workflow installs, builds a store, and runs the eval on every push.

**UI (the console):**

- **Docker:** `docker build -t relate-rca . && docker run -p 7860:7860 relate-rca`
  (the image builds the world and runs eval during build).
- **Render:** `render.yaml` deploys the console as a web service; set `STORE_PATH` to
  choose which committed store it opens (`data/real_repo.rl` for the judge-facing demo).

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
