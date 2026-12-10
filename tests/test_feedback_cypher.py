"""Tests for read-only Cypher explorer and human-in-the-loop Case feedback."""

import pytest


def test_readonly_cypher_allows_match_and_blocks_writes(db):
    res = db.run_readonly_cypher("MATCH (s:Service) RETURN s.name AS name LIMIT 5")
    assert res["count"] == 5
    assert res["columns"] == ["name"]

    for bad in [
        "CREATE (n:Evil {x: 1})",
        "MATCH (s:Service) DETACH DELETE s",
        "MATCH (s:Service) SET s.tier = 'low'",
    ]:
        with pytest.raises(ValueError):
            db.run_readonly_cypher(bad)


def test_human_feedback_confirms_and_overrides_case(db, agent):
    agent.run("INC-0001")
    conf = db.record_feedback("INC-0001", confirmed=True, note="Looks right")
    assert conf["human_verified"] is True
    assert conf["confidence"] == 0.99

    ovr = db.record_feedback("INC-0001", confirmed=True, corrected_service="redis-cache", note="Actually redis")
    assert ovr["root_cause_service"] == "redis-cache"
    assert ovr["human_corrected"] is True
    cases = db.recall_cases(service="redis-cache")
    assert any(c["incident_id"] == "INC-0001" for c in cases)
