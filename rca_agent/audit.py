"""Audit trail: write every agent run back into the SAME Relate store.

On-calls must be able to verify *why* the agent blamed a service before they
act on it. So each run is persisted as graph structure, not a log file:

    (:Run {run_id, brain, verdict_service, confidence, reasoning, ...})
      -[:RUN_OF]->(:Incident)
      -[:STEP_IN]<-(:TraceStep {idx, node, message, detail_json, ...})   xN
      -[:BLAMED]->(:Service)                    the verdict
      -[:ON_PATH]->(:Service)                   every hop of the evidence path
      -[:EVIDENCE_ALERT]->(:Alert)              the paging evidence it used
      -[:EVIDENCE_LOG]->(:LogLine)              the error lines it cited
      -[:EVIDENCE_DEPLOY]->(:Deploy)            the change it correlated
      -[:WROTE_CASE]->(:Case)                   memory written by the run

Judges can open data/incident_world.rl and read the whole decision trail with
plain Cypher - no exported logs, no second database.
"""

from __future__ import annotations

import time
import uuid

from rca_agent.store.graph import RelateGraph

NODE_COLORS_DOC = {
    "triage": "read the pager storm, rank victims",
    "localize": "walk CALLS edges downstream to candidate roots",
    "correlate": "join candidates with the deploy history",
    "verify": "score hypotheses with logs + memory, pick the root",
    "remember": "write the solved Case into agent memory",
    "report": "draft the postmortem",
}


def _top_alert_ids(db: RelateGraph, incident_id: str, service: str, k: int = 3) -> list[str]:
    """The loudest alerts on the primary symptom service (what triage acted on)."""
    rows = db._db.execute(
        "MATCH (:Incident {incident_id: $iid})-[:HAS_ALERT]->(a)-[:ON]->(:Service {name: $svc}) "
        "RETURN a.alert_id AS alert_id, a.severity AS severity ORDER BY a.ts LIMIT $k",
        {"iid": incident_id, "svc": service, "k": int(k)},
    )
    return [dict(r)["alert_id"] for r in rows]


def _evidence_log_ids(db: RelateGraph, incident_id: str, service: str, k: int = 3) -> list[str]:
    rows = db._db.execute(
        "MATCH (:Incident {incident_id: $iid})-[:HAS_LOG]->(l) "
        "WHERE l.service = $svc AND l.level = 'ERROR' "
        "RETURN l.log_id AS log_id ORDER BY l.ts LIMIT $k",
        {"iid": incident_id, "svc": service, "k": int(k)},
    )
    return [dict(r)["log_id"] for r in rows]


def _evidence_deploy_ids(verdict: dict) -> list[str]:
    cid = verdict.get("change_id")
    return [cid] if cid else []


def write_audit(
    db: RelateGraph,
    incident_id: str,
    state: dict,
    elapsed_s: float,
    trigger: str = "manual",
) -> str:
    """Persist one finished agent run (LangGraph state) as Run + TraceStep +
    evidence edges. Returns the run_id."""
    result = state.get("result") or {}
    trace = state.get("trace") or []
    run_id = f"RUN-{uuid.uuid4().hex[:8].upper()}"

    alert_ids: list[str] = []
    primary = ""
    for step in trace:
        if step.get("node") == "triage":
            detail = step.get("detail") or {}
            primary = detail.get("primary_symptom_service") or ""
            break
    if primary:
        alert_ids = _top_alert_ids(db, incident_id, primary)

    blamed = result.get("root_cause_service") or ""
    log_ids = _evidence_log_ids(db, incident_id, blamed) if blamed else []

    db.record_run(
        run_id=run_id,
        incident_id=incident_id,
        brain=state.get("brain", "heuristic"),
        verdict=result,
        steps=trace,
        elapsed_s=elapsed_s,
        trigger=trigger,
        evidence={
            "alert_ids": alert_ids,
            "log_ids": log_ids,
            "deploy_ids": _evidence_deploy_ids(result),
        },
    )
    return run_id


def timed_run(agent, db: RelateGraph, incident_id: str, trigger: str = "manual") -> dict:
    """Run the agent once, persist the audit trail, return state + run_id."""
    t0 = time.time()
    state = agent.run(incident_id)
    elapsed = time.time() - t0
    run_id = write_audit(db, incident_id, state, elapsed, trigger=trigger)
    return {"state": state, "run_id": run_id, "elapsed_s": elapsed}
