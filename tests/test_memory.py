"""The memory loop: write -> recall -> clear, on the same store."""


def test_remember_then_recall_roundtrip(db):
    db.clear_memory()
    case = db.remember_case(
        {
            "root_cause_service": "payments-svc",
            "change_id": "CHG-9999",
            "change_type": "config_change",
            "confidence": 0.9,
            "evidence_path": ["api-gateway", "checkout-svc", "payments-svc"],
        },
        incident_id="INC-TEST",
        onset_ts="2025-10-14T09:12:00Z",
        brain="heuristic",
    )
    assert case["root_cause_service"] == "payments-svc"
    hits = db.recall_cases(service="payments-svc")
    assert len(hits) == 1 and hits[0]["change_id"] == "CHG-9999"
    # recall excludes the current incident when asked
    assert db.recall_cases(service="payments-svc", exclude_incident="INC-TEST") == []
    # filtering by change type works
    assert db.recall_cases(change_type="config_change")
    assert not db.recall_cases(change_type="migration")
    db.clear_memory()
    assert db.case_count() == 0


def test_cold_agent_writes_nothing(db):
    from rca_agent.agent.graph import make_rca_agent

    cold = make_rca_agent(None, db, write_memory=False)
    db.clear_memory()
    state = cold.run("INC-0005")
    assert state["remembered"] is None
    assert db.case_count() == 0
    assert state["result"]["root_cause_service"] == db.get_incident("INC-0005")["ground_truth"]["root_cause_service"]
