"""End-to-end: the agent solves the showcase incident and writes memory."""


def test_agent_solves_showcase_incident(agent, db):
    state = agent.run("INC-0001")
    gt = db.get_incident("INC-0001")["ground_truth"]
    result = state["result"]
    assert result["root_cause_service"] == gt["root_cause_service"]
    assert result["change_id"] == gt["change_id"]
    # evidence path cites the dependency walk
    assert result["evidence_path"] and result["evidence_path"][0] in {
        c["name"] for c in db.upstream(gt["root_cause_service"])
    } | {gt["root_cause_service"]}


def test_remember_node_wrote_a_case(agent, db):
    n_before = db.case_count()
    state = agent.run("INC-0002")
    assert state["remembered"] is not None
    assert state["remembered"]["root_cause_service"] == state["result"]["root_cause_service"]
    assert db.case_count() == n_before + 1
    nodes = [s["node"] for s in state["trace"]]
    assert nodes == ["triage", "localize", "correlate", "verify", "remember", "report"]


def test_memory_boosts_precedent_service(db, agent):
    """Seed memory with a verified case blaming the same service as INC-0002's ground truth,
    then solve INC-0002: the reasoning must cite the precedent (the
    'trusted memory makes the agent better' mechanism), deterministically."""
    db.clear_memory()
    target = db.get_incident("INC-0002")["ground_truth"]["root_cause_service"]
    db.remember_case(
        {
            "root_cause_service": target,
            "change_id": "CHG-9001",
            "change_type": "config_change",
            "confidence": 0.85,
            "evidence_path": [target],
        },
        incident_id="INC-SEED",
        onset_ts="2025-09-10T00:00:00Z",
        brain="heuristic",
    )
    # Only human-verified memory influences scoring (prevents unverified self-diagnoses
    # from poisoning later incidents).
    db.record_feedback("INC-SEED", confirmed=True, note="verified seed case")
    state = agent.run("INC-0002")
    assert state["result"]["root_cause_service"] == target
    assert "Memory precedent" in state["result"]["reasoning"]
    assert "INC-SEED" in state["result"]["reasoning"]
    db.clear_memory()
