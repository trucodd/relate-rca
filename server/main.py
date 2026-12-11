#!/usr/bin/env python3
"""relate-rca live console: one FastAPI process serving the SPA + APIs.

Still ONE database: the embedded Relate store at data/incident_world.rl.
The API is a thin window into it.

Concurrency model (Relate is an embedded, thread-affine engine):
  * exactly ONE store connection, opened on the process main thread
  * every endpoint is `async def`, so all store access runs on the
    event-loop thread - the same thread that owns the connection
  * the eval job is an asyncio task on the same loop that yields between
    incidents, so the console stays responsive while it runs
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import networkx as nx
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from rca_agent.agent.graph import make_rca_agent
from rca_agent.audit import timed_run
from rca_agent.config import settings
from rca_agent.evals.harness import evaluate_predictor, save_summary
from rca_agent.importers import ImportError_, import_compose, import_github_commits, import_otel_traces, sample_import
from rca_agent.ingest import IngestError, normalize, sample_payload
from rca_agent.llm import make_chat_model
from rca_agent.schema import Prediction
from rca_agent.store.graph import RelateGraph
from rca_agent.utils import shift

db: RelateGraph = None            # opened at startup, used from the loop thread
agent = None                      # RCA agent (LLM brain if configured)
chat_model = None
_positions: dict | None = None
_eval_jobs: dict = {}             # job_id -> status dict
_eval_running = False
_ready = False
_init_error: str | None = None


def compute_positions(services: list[str], edges: list[tuple[str, str]]) -> dict:
    """Deterministic layout for the console graph.

    Uses a spring layout then applies a small spacing pass so service labels
    don't overlap in the preset Cytoscape view.
    """
    G = nx.DiGraph()
    G.add_nodes_from(services)
    G.add_edges_from(edges)
    if not services:
        return {}
    if len(services) == 1:
        return {services[0]: {"x": 0.5, "y": 0.5}}
    k = 2.8 / max(1, len(services)) ** 0.5
    pos0 = nx.spring_layout(G, seed=11, k=k, iterations=400)

    # Light repulsion pass to reduce label collisions.
    names = list(pos0.keys())
    for _ in range(120):
        moved = False
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = names[i], names[j]
                ax, ay = pos0[a]
                bx, by = pos0[b]
                dx, dy = ax - bx, ay - by
                dist = (dx * dx + dy * dy) ** 0.5 or 1e-9
                min_dist = 0.24
                if dist < min_dist:
                    push = (min_dist - dist) / 2
                    ux, uy = dx / dist, dy / dist
                    pos0[a] = (ax + ux * push, ay + uy * push)
                    pos0[b] = (bx - ux * push, by - uy * push)
                    moved = True
        if not moved:
            break

    xs = [p[0] for p in pos0.values()]
    ys = [p[1] for p in pos0.values()]
    X0, X1, Y0, Y1 = 0.06, 0.94, 0.08, 0.92
    span_x = (max(xs) - min(xs)) or 1e-9
    span_y = (max(ys) - min(ys)) or 1e-9
    return {
        name: {
            "x": round(X0 + (p[0] - min(xs)) / span_x * (X1 - X0), 5),
            "y": round(Y0 + (p[1] - min(ys)) / span_y * (Y1 - Y0), 5),
        }
        for name, p in pos0.items()
    }


def get_positions() -> dict:
    global _positions
    if _positions is None:
        services = [s["name"] for s in db.all_services()]
        edges = [
            (dict(r)["src"], dict(r)["dst"])
            for r in db._db.execute(
                "MATCH (a:Service)-[:CALLS]->(b:Service) "
                "RETURN a.name AS src, b.name AS dst"
            )
        ]
        _positions = compute_positions(services, edges)
    return _positions


def _ingest_payload_into_store(pl) -> dict:
    """Write one normalized webhook payload into the store (incident + alerts
    + change events). Returns the incident summary."""
    seq = db.next_seq("WEB-", "Incident", "incident_id")
    db.ingest_incident(pl.incident_id, pl.onset_ts, pl.source, pl.title, pl.severity)
    for svc in {a["service"] for a in pl.alerts} | {d["service"] for d in pl.deploys}:
        if not db.service_exists(svc):
            db.upsert_ingested_service(svc)
    for i, a in enumerate(pl.alerts, start=1):
        db.ingest_alert(
            pl.incident_id, f"ALW-{seq:04d}-{i}", a["ts"], a["service"],
            a["metric"], a["value"], a["severity"], a["message"],
        )
    new_deploys = []
    for d in pl.deploys:
        if db.ingest_deploy(d["change_id"], d["ts"], d["service"], d["author"],
                            d["change_type"], d["description"], d["risk"]):
            new_deploys.append(d["change_id"])
    return {"incident": pl.incident_id, "new_deploys": new_deploys,
            "n_alerts": len(pl.alerts), "title": pl.title}


class IngestBody(BaseModel):
    payload: dict


def _prediction_from_state(iid: str, state: dict) -> Prediction:
    r = state.get("result") or {}
    p = Prediction(
        incident_id=iid,
        predicted_service=r.get("root_cause_service", "unknown"),
        predicted_change_id=r.get("change_id", ""),
        rationale=r.get("reasoning", ""),
    )
    p.tool_calls = state.get("tool_calls", 0)
    p.steps = state.get("steps", 0)
    return p



class CypherBody(BaseModel):
    query: str
    params: dict = {}


class FeedbackBody(BaseModel):
    confirmed: bool = True
    corrected_service: str = ""
    note: str = ""


class ImportBody(BaseModel):
    payload: object


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        global db, agent, chat_model, _ready, _init_error
        if not _ready and _init_error is None:
            try:
                if db is None:
                    db = RelateGraph(settings.store_path)
                if agent is None:
                    chat_model = make_chat_model(settings)
                    agent = make_rca_agent(chat_model, db)
                _ready = True
                print(f"[rca] ready brain={agent.brain} store={settings.store_path}", flush=True)
            except Exception as exc:
                _init_error = f"{type(exc).__name__}: {exc}"
                print(f"[rca] init failed: {_init_error}", flush=True)
        yield

    app = FastAPI(title="relate-rca live console", docs_url="/api/docs", lifespan=lifespan)

    @app.middleware("http")
    async def fresh_assets(request, call_next):
        resp = await call_next(request)
        if request.url.path.startswith("/assets"):
            # static files change between sessions; never let stale JS/CSS win
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    @app.get("/api/world")
    async def world():
        return {
            "counts": db.counts(),
            "brain": agent.brain,
            "llm_provider": settings.llm_provider or None,
            "store_path": str(db.db_path.relative_to(ROOT)),
            "store_bytes": db.db_path.stat().st_size,
            "cypher_examples": [
                "MATCH (i:Incident)-[:ROOT_CAUSE]->(s) RETURN i.incident_id, s.name",
                "MATCH (c:Case)-[:BLAMES]->(s) RETURN c.incident_id, s.name",
                "MATCH (r:Run)-[:BLAMED]->(s) RETURN r.run_id, r.verdict_service, s.name",
            ],
        }

    @app.get("/api/graph")
    async def graph():
        services = db.all_services()
        edges = [
            {"source": dict(r)["src"], "target": dict(r)["dst"]}
            for r in db._db.execute(
                "MATCH (a:Service)-[c:CALLS]->(b:Service) "
                "RETURN a.name AS src, b.name AS dst"
            )
        ]
        return {"services": services, "edges": edges, "positions": get_positions()}

    @app.get("/api/incidents")
    async def incidents():
        rows = list(db._db.execute(
            "MATCH (i:Incident) "
            "RETURN i.incident_id AS incident_id, i.onset_ts AS onset_ts, "
            "i.source AS source, i.title AS title, i.severity AS severity, "
            "i.showcase AS showcase ORDER BY i.incident_id"
        ))
        runs = list(db._db.execute(
            "MATCH (r:Run) RETURN DISTINCT r.incident_id AS incident_id"
        ))
        covered = {dict(r)["incident_id"] for r in runs}
        out = []
        for row in rows:
            d = dict(row)
            d["analyzed"] = d["incident_id"] in covered
            out.append(d)
        return {"incidents": out}

    @app.get("/api/incident/{iid}")
    async def incident_detail(iid: str):
        try:
            inc = db.get_incident(iid)
        except KeyError:
            raise HTTPException(404, f"unknown incident {iid}")
        alerts = db.get_alerts(iid)
        logs = db.search_logs(iid, level="ERROR", limit=12)
        onset = inc["onset_ts"]
        deploys = db.get_deploys(shift(onset, -90), shift(onset, 10))
        runs = db.list_runs(incident_id=iid, limit=10)
        case_rows = list(db._db.execute(
            "MATCH (c:Case {incident_id: $iid}) RETURN c LIMIT 1", {"iid": iid}
        ))
        case_row = None
        if case_rows:
            node = dict(case_rows[0])["c"]
            c = node.properties if hasattr(node, "properties") else dict(node)
            case_row = {
                "root_cause_service": c.get("root_cause_service"),
                "change_id": c.get("change_id"),
                "change_type": c.get("change_type"),
                "confidence": c.get("confidence"),
                "evidence_path": c.get("evidence_path"),
            }
        return {
            "incident": inc,
            "alerts": alerts,
            "error_logs": logs,
            "deploys": deploys,
            "runs": runs,
            "case": case_row,
        }

    @app.post("/api/agent/run/{iid}")
    async def agent_run(iid: str, trigger: str = Query("manual")):
        try:
            db.get_incident(iid)
        except KeyError:
            raise HTTPException(404, f"unknown incident {iid}")
        outcome = timed_run(agent, db, iid, trigger=trigger)
        state = outcome["state"]
        return {
            "run_id": outcome["run_id"],
            "elapsed_s": outcome["elapsed_s"],
            "verdict": state.get("result") or {},
            "triage": state.get("triage") or {},
            "candidates": state.get("candidates") or [],
            "hypotheses": state.get("hypotheses") or [],
            "remembered": state.get("remembered"),
            "postmortem_md": state.get("postmortem_md") or "",
            "trace": state.get("trace") or [],
            "counts": db.counts(),
            "ground_truth": db.get_incident(iid)["ground_truth"],
        }

    @app.post("/api/agent/reset-memory")
    async def reset_memory():
        removed = db.clear_memory()
        return {"removed_cases": removed, "counts": db.counts()}

    @app.get("/api/cases")
    async def cases():
        rows = list(db._db.execute(
            "MATCH (c:Case)-[:BLAMES]->(s) "
            "RETURN c.incident_id AS incident_id, s.name AS service, "
            "c.change_id AS change_id, c.change_type AS change_type, "
            "c.confidence AS confidence, c.brain AS brain, c.ts AS ts "
            "ORDER BY c.ts"
        ))
        return {"cases": [dict(r) for r in rows], "count": len(rows)}

    @app.get("/api/runs")
    async def runs(limit: int = 20, incident_id: str | None = None):
        return {"runs": db.list_runs(limit=min(limit, 100), incident_id=incident_id)}

    @app.get("/api/run/{run_id}")
    async def run_detail(run_id: str):
        run = db.get_run(run_id)
        if not run:
            raise HTTPException(404, f"unknown run {run_id}")
        return {"run": run}

    async def _do_ingest(body_payload: dict, source: str, auto_diagnose: bool) -> dict:
        try:
            pl = normalize(body_payload, force_format=source,
                           generic_seq=db.next_seq("WEB-", "Incident", "incident_id"))
            written = _ingest_payload_into_store(pl)
            result = {"ingested": written, "source_format": pl.source,
                      "incident_id": pl.incident_id, "title": pl.title,
                      "severity": pl.severity, "onset_ts": pl.onset_ts}
            if auto_diagnose:
                outcome = timed_run(agent, db, pl.incident_id, trigger="webhook")
                state = outcome["state"]
                result["run_id"] = outcome["run_id"]
                result["elapsed_s"] = outcome["elapsed_s"]
                result["verdict"] = state.get("result") or {}
                result["triage"] = state.get("triage") or {}
                result["candidates"] = state.get("candidates") or []
                result["hypotheses"] = state.get("hypotheses") or []
                result["remembered"] = state.get("remembered")
                result["trace"] = state.get("trace") or []
                result["counts"] = db.counts()
            return result
        except IngestError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/api/ingest/webhook")
    async def ingest_webhook(body: IngestBody, source: str = Query("auto"),
                             auto_diagnose: bool = Query(True)):
        return await _do_ingest(body.payload, source, auto_diagnose)

    @app.post("/api/ingest/simulate/{kind}")
    async def ingest_simulate(kind: str, auto_diagnose: bool = Query(True)):
        if kind not in {"pagerduty", "datadog", "storm"}:
            raise HTTPException(404, "kind must be pagerduty | datadog | storm")
        fmt = {"storm": "generic"}.get(kind, kind)
        return await _do_ingest(sample_payload(kind), fmt, auto_diagnose)

    @app.get("/api/ingest/samples")
    async def ingest_samples():
        return {"samples": {k: sample_payload(k) for k in ("pagerduty", "datadog", "storm")}}

    @app.get("/api/eval/results")
    async def eval_results():
        out_dir = settings.data_dir / "eval_results"
        results = []
        if out_dir.exists():
            for p in sorted(out_dir.glob("eval_*.json")):
                try:
                    results.append({"file": p.name,
                                    "summary": json.loads(p.read_text(encoding="utf-8"))})
                except ValueError:
                    continue
        return {"results": results}

    async def _eval_job(job_id: str) -> None:
        global _eval_running
        st = _eval_jobs[job_id]
        try:
            # Score incidents with baked-in ground truth OR a human-verified Case.
            rows = db._db.execute(
                "MATCH (i:Incident) "
                "OPTIONAL MATCH (c:Case {incident_id: i.incident_id}) "
                "WITH i, c "
                "WHERE i.root_cause_service IS NOT NULL "
                "   OR coalesce(c.human_verified, false) = true "
                "RETURN DISTINCT i.incident_id AS incident_id ORDER BY i.incident_id"
            )
            incident_ids = [dict(r)["incident_id"] for r in rows]
            if not incident_ids:
                st.update({
                    "status": "done",
                    "phase": "no-ground-truth",
                    "message": "No ground-truth incidents yet — confirm verdicts or import a benchmark",
                    "summaries": [],
                })
                return

            # Snapshot ground truth before phases clear memory (verified cases may be the source).
            gt_map = {iid: (db.get_incident(iid).get("ground_truth") or {}) for iid in incident_ids}
            _real_get_incident = db.get_incident

            def _get_incident_with_snapshot(iid: str) -> dict:
                inc = _real_get_incident(iid)
                gt = inc.get("ground_truth") or {}
                if not gt.get("root_cause_service") and gt_map.get(iid, {}).get("root_cause_service"):
                    snap = gt_map[iid]
                    inc["ground_truth"] = snap
                    inc["propagation"] = snap.get("propagation_path", [])
                return inc

            db.get_incident = _get_incident_with_snapshot  # type: ignore[assignment]
            try:
                tag = "heuristic" if chat_model is None else settings.llm_provider

                async def run_phase(name: str, write_memory: bool, tag_suffix: str):
                    st["phase"] = f"{name}: clearing memory"
                    db.clear_memory()
                    phase_agent = make_rca_agent(chat_model, db, write_memory=write_memory)

                    def predict(iid: str) -> Prediction:
                        state = phase_agent.run(iid)
                        st["phase"] = f"{name}: {iid}"
                        pred = _prediction_from_state(iid, state)
                        # Simulate human-in-the-loop: confirm correct cases into trusted memory;
                        # leave wrong cases unverified so they cannot poison later incidents.
                        if write_memory:
                            gt = db.get_incident(iid)["ground_truth"]
                            if pred.predicted_service == gt.get("root_cause_service"):
                                db.record_feedback(iid, confirmed=True, note="auto-verified (eval correct)")
                        return pred

                    summary = evaluate_predictor(
                        f"graph-agent({tag}, {tag_suffix})", predict,
                        incident_ids, db, quiet=True)
                    save_summary(summary, settings.data_dir, f"agent_{tag}_{tag_suffix}")
                    return summary

                s_cold = await run_phase("memory-cold", False, "cold")
                await asyncio.sleep(0)
                s_warm = await run_phase("memory-warm", True, "warm")
                await asyncio.sleep(0)

                st["phase"] = "naive-rag baseline"
                from rca_agent.baseline.naive_rag import NaiveRAG
                rag = NaiveRAG(db)

                def predict_rag(iid: str) -> Prediction:
                    st["phase"] = f"naive-rag: {iid}"
                    return rag.predict(iid)

                s_rag = evaluate_predictor("naive-rag", predict_rag, incident_ids, db, quiet=True)
                save_summary(s_rag, settings.data_dir, "naive_rag")

                st.update({
                    "status": "done",
                    "phase": "complete",
                    "summaries": [s_cold.model_dump(), s_warm.model_dump(),
                                  s_rag.model_dump()],
                })
            finally:
                db.get_incident = _real_get_incident  # type: ignore[assignment]
        except Exception as exc:  # surface any failure to the UI
            st.update({"status": "error", "phase": "failed",
                       "error": f"{type(exc).__name__}: {exc}"})
        finally:
            _eval_running = False

    @app.post("/api/eval/run")
    async def eval_run():
        global _eval_running
        if _eval_running:
            raise HTTPException(409, "an eval job is already running")
        job_id = time.strftime("eval-%Y%m%d-%H%M%S")
        _eval_jobs[job_id] = {"status": "running", "phase": "starting", "started": job_id}
        _eval_running = True
        asyncio.create_task(_eval_job(job_id))
        return {"job_id": job_id}

    @app.get("/api/eval/status/{job_id}")
    async def eval_status(job_id: str):
        job = _eval_jobs.get(job_id)
        if not job:
            raise HTTPException(404, "unknown eval job")
        return job

    @app.post("/api/cypher")
    async def run_cypher(body: CypherBody):
        try:
            return db.run_readonly_cypher(body.query, body.params)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        except Exception as exc:
            raise HTTPException(400, f"Cypher error: {exc}")

    @app.post("/api/feedback/{iid}")
    async def submit_feedback(iid: str, body: FeedbackBody):
        try:
            db.get_incident(iid)
        except KeyError:
            raise HTTPException(404, f"unknown incident {iid}")
        updated = db.record_feedback(
            incident_id=iid,
            confirmed=body.confirmed,
            corrected_service=body.corrected_service.strip() or None,
            note=body.note.strip(),
        )
        return {"feedback": updated, "counts": db.counts()}

    @app.get("/api/import/samples")
    async def import_samples():
        return {"samples": {k: sample_import(k) for k in ("otel", "compose", "github")}}

    @app.post("/api/import/{kind}")
    async def import_artifact(kind: str, body: ImportBody, auto_diagnose: bool = Query(True)):
        global _positions
        try:
            if kind == "otel":
                res = import_otel_traces(db, body.payload if isinstance(body.payload, dict) else json.loads(str(body.payload)), create_incident_on_error=True)
                _positions = None
                if auto_diagnose and res.get("incident_id"):
                    outcome = timed_run(agent, db, res["incident_id"], trigger="otel-import")
                    res["run_id"] = outcome["run_id"]
                    res["verdict"] = outcome["state"].get("result") or {}
            elif kind == "compose":
                res = import_compose(db, body.payload)
                _positions = None
            elif kind == "github":
                res = import_github_commits(db, body.payload if isinstance(body.payload, dict) else json.loads(str(body.payload)))
            else:
                raise HTTPException(404, "kind must be otel | compose | github")
            res["counts"] = db.counts()
            return res
        except ImportError_ as exc:
            raise HTTPException(422, str(exc))
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @app.get("/api/health")
    async def health():
        return {
            "ok": True,
            "ready": _ready,
            "brain": agent.brain if agent else None,
            "jobs": len(_eval_jobs),
            "error": _init_error,
        }

    # ---- static SPA (same origin, port 3000) ---- #
    app.mount("/assets", StaticFiles(directory=ROOT / "server" / "static"), name="assets")

    @app.get("/")
    async def index():
        return FileResponse(ROOT / "server" / "static" / "index.html")

    return app


def main() -> None:
    global db, agent, chat_model, _ready, _init_error
    import uvicorn

    port = int(os.environ.get("PORT", "3000"))
    print(f"[rca] starting on 0.0.0.0:{port} store={settings.store_path}", flush=True)
    try:
        # Init on the main thread (same thread uvicorn will use): relate-db is thread-affine.
        db = RelateGraph(settings.store_path)
        chat_model = make_chat_model(settings)
        agent = make_rca_agent(chat_model, db)
        _ready = True
        print(f"[rca] ready brain={agent.brain}", flush=True)
    except Exception as exc:
        _init_error = f"{type(exc).__name__}: {exc}"
        print(f"[rca] init failed (will still serve health): {_init_error}", flush=True)
    uvicorn.run(create_app(), host="0.0.0.0", port=port, log_level="info")


if __name__ == "__main__":
    main()
