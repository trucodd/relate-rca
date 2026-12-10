"""Tests for the audit trail: every agent run becomes (:Run) + (:TraceStep)
nodes with blame/evidence edges inside the SAME store."""

import time

from rca_agent.audit import timed_run


def test_run_persists_full_trace(db, agent):
    iid = db.list_incidents()[0]["incident_id"]
    outcome = timed_run(agent, db, iid, trigger="test")
    run_id = outcome["run_id"]

    run = db.get_run(run_id)
    assert run is not None
    assert run["incident_id"] == iid
    assert run["trigger"] == "test"
    assert len(run["steps"]) == 6  # triage..report
    nodes = [s["node"] for s in run["steps"]]
    assert nodes == ["triage", "localize", "correlate", "verify", "remember", "report"]
    assert run["verdict_service"]
    assert run["elapsed_s"] > 0


def test_blamed_and_path_edges(db, agent):
    iid = db.list_incidents()[0]["incident_id"]
    outcome = timed_run(agent, db, iid, trigger="test")
    run_id = outcome["run_id"]
    run = db.get_run(run_id)

    blamed = list(db._db.execute(
        f"MATCH (:Run {{run_id: '{run_id}'}})-[:BLAMED]->(s) RETURN s.name AS name"))
    assert {dict(r)["name"] for r in blamed} == {run["verdict_service"]}

    on_path = list(db._db.execute(
        f"MATCH (:Run {{run_id: '{run_id}'}})-[:ON_PATH]->(s) RETURN s.name AS name"))
    assert {dict(r)["name"] for r in on_path} >= set(run["evidence_path"] or [])


def test_evidence_edges_exist(db, agent):
    iid = db.list_incidents()[0]["incident_id"]
    outcome = timed_run(agent, db, iid, trigger="test")
    run_id = outcome["run_id"]

    alerts = list(db._db.execute(
        f"MATCH (:Run {{run_id: '{run_id}'}})-[:EVIDENCE_ALERT]->(a) RETURN count(a) AS n"))
    assert dict(alerts[0])["n"] >= 1


def test_run_list_per_incident(db, agent):
    iid = db.list_incidents()[0]["incident_id"]
    timed_run(agent, db, iid, trigger="test")
    runs = db.list_runs(incident_id=iid, limit=10)
    assert runs and all(r["incident_id"] == iid for r in runs)


def test_steps_carry_parsed_detail_and_tools(db, agent):
    """get_run_steps must return plain dicts with parsed 'detail' and
    'tool_calls' (relate Row mutation regression)."""
    iid = db.list_incidents()[0]["incident_id"]
    outcome = timed_run(agent, db, iid, trigger="test")
    steps = db.get_run_steps(outcome["run_id"])
    assert "detail" in steps[0] and "detail_json" not in steps[0]
    assert "tool_calls" in steps[0] and "tool_calls_json" not in steps[0]
    triage = next(s for s in steps if s["node"] == "triage")
    assert "primary_symptom_service" in triage["detail"]


def test_timed_run_measures_elapsed(db, agent):
    iid = db.list_incidents()[0]["incident_id"]
    t0 = time.time()
    outcome = timed_run(agent, db, iid, trigger="test")
    assert outcome["elapsed_s"] <= time.time() - t0 + 0.5
