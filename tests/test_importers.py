"""Tests for OpenTelemetry, Docker Compose, and GitHub commit importers."""

import json

import pytest

from rca_agent.importers import (
    import_compose,
    import_github_commits,
    import_otel_traces,
    sample_import,
)
from rca_agent.store.graph import RelateGraph


@pytest.fixture()
def db(world_dir, tmp_path):
    """Fresh store per test so imports don't pollute the shared session DB."""
    store = RelateGraph(tmp_path / "import_world.rl")
    store.load_world(
        json.loads((world_dir / "world.json").read_text(encoding="utf-8")),
        json.loads((world_dir / "ops.json").read_text(encoding="utf-8")),
    )
    yield store
    store.close()


def test_import_otel_creates_edges_and_incident(db):
    res = import_otel_traces(db, sample_import("otel"), create_incident_on_error=True)
    assert res["source"] == "opentelemetry"
    assert res["error_spans"] == 3
    assert res["incident_id"] and res["incident_id"].startswith("OTEL-")
    assert any(e["from"] == "checkout-svc" and e["to"] == "payments-svc" for e in res["edges_upserted"])
    alerts = db.get_alerts(res["incident_id"])
    assert len(alerts) >= 2


def test_import_compose_creates_service_edges(db):
    res = import_compose(db, sample_import("compose"))
    assert res["source"] == "docker-compose"
    assert "edge-proxy" in res["services"]
    assert any(e["from"] == "edge-proxy" and e["to"] == "api-gateway" for e in res["edges_upserted"])


def test_import_github_commits_creates_deploy(db):
    before = db.counts()["deploys"]
    res = import_github_commits(db, sample_import("github"))
    assert res["source"] == "github"
    assert res["count"] == 1
    assert res["deploys_imported"][0]["change_type"] == "config_change"
    assert db.counts()["deploys"] == before + 1
