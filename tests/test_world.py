"""The one-file world: counts, ground truth, and Cypher-read events."""


def test_counts_match_generator(db):
    c = db.counts()
    assert c["services"] == 30
    assert c["calls"] == 53
    assert c["incidents"] == 8
    assert c["deploys"] >= 60          # background deploys + root + distractors
    assert c["alerts"] > 20            # each incident pages at least twice
    assert c["log_lines"] > 300        # minute-by-minute incident windows


def test_ground_truth_is_in_the_graph(db):
    inc = db.get_incident("INC-0001")
    assert inc["showcase"] is True
    gt = inc["ground_truth"]
    assert gt["root_cause_service"] == "payments-svc"
    assert gt["change_id"].startswith("CHG-")
    assert gt["propagation_path"][0] == "payments-svc"


def test_alerts_and_logs_are_connected_events(db):
    alerts = db.get_alerts("INC-0001")
    assert alerts and all(a["service"] for a in alerts)
    # alerts attach to services via (:Alert)-[:ON]->(:Service)
    row = db._db.execute(
        "MATCH (:Incident {incident_id: 'INC-0001'})-[:HAS_ALERT]->(a)-[:ON]->(s) "
        "RETURN s.name AS svc LIMIT 1"
    ).fetchone()
    assert row and row["svc"] == alerts[0]["service"]
    # keyword search works on LogLine messages
    lines = db.search_logs("INC-0001", keyword="pool", limit=5)
    assert lines and all("pool" in l["message"] for l in lines)


def test_topology_direction_semantics(db):
    # (a)-[:CALLS]->(b) means a depends on b: checkout is a caller of payments
    callers = {c["name"] for c in db.upstream("payments-svc")}
    assert "checkout-svc" in callers and "orders-svc" in callers
    # downstream of checkout includes payments
    deps = {d["name"] for d in db.downstream("checkout-svc")}
    assert "payments-svc" in deps
    # multi-hop shared dependency via Cypher variable-length path
    shared = {s["name"] for s in db.shared_dependencies(["checkout-svc", "cart-svc"])}
    assert "redis-cache" in shared
    path = db.find_path("api-gateway", "payments-svc")
    assert path[0] == "api-gateway" and path[-1] == "payments-svc"
