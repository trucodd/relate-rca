"""Tests for live webhook ingestion: format detection, normalization, and
store writes. Ingested incidents carry no ground truth - observations only.

The write tests use a dedicated per-module store so the shared session store
(whose exact counts other tests assert) stays untouched."""

import json

import pytest

from rca_agent.ingest import IngestError, detect_format, normalize, sample_payload
from rca_agent.store.graph import RelateGraph


@pytest.fixture(scope="module")
def idb(world_dir):
    """Own store for ingestion writes (isolated from the shared session db)."""
    store = RelateGraph(world_dir / "ingest_world.rl")
    store.load_world(
        json.loads((world_dir / "world.json").read_text(encoding="utf-8")),
        json.loads((world_dir / "ops.json").read_text(encoding="utf-8")),
    )
    yield store
    store.close()


def test_detect_format():
    assert detect_format(sample_payload("pagerduty")) == "pagerduty"
    assert detect_format(sample_payload("datadog")) == "datadog"
    assert detect_format(sample_payload("storm")) == "generic"


def test_normalize_pagerduty():
    pl = normalize(sample_payload("pagerduty"))
    assert pl.source == "pagerduty"
    assert pl.incident_id.startswith("PD-")
    services = {a["service"] for a in pl.alerts}
    assert "checkout-svc" in services
    assert "api-gateway" in services
    assert all(a["severity"] in {"critical", "high", "medium", "low"} for a in pl.alerts)


def test_normalize_datadog_parses_tags():
    pl = normalize(sample_payload("datadog"))
    assert pl.source == "datadog"
    assert pl.alerts[0]["service"] == "checkout-svc"
    assert pl.alerts[0]["metric"] == "p99_latency_ms"
    assert pl.alerts[0]["value"] == 4120.0
    assert pl.severity in {"critical", "high"}


def test_normalize_generic_requires_service():
    payload = {"alerts": [{"metric": "error_rate_pct", "value": 10.0}]}
    with pytest.raises(IngestError):
        normalize(payload, force_format="generic")


def test_generic_carries_deploys():
    payload = {
        "onset_ts": "2026-12-10T09:00:00Z",
        "alerts": [{"service": "api-gateway", "severity": "high"}],
        "deploys": [{"service": "payments-svc", "change_type": "config_change",
                     "change_id": "CHG-T1"}],
    }
    pl = normalize(payload, force_format="generic", generic_seq=1)
    assert pl.incident_id == "WEB-0001"
    assert pl.deploys[0]["change_id"] == "CHG-T1"
    assert pl.alerts[0]["service"] == "api-gateway"


def test_unknown_service_is_created_once_and_alerts_linked(idb):
    payload = {
        "incident_id": "WEB-TEST-1",
        "onset_ts": "2026-12-10T09:00:00Z",
        "title": "test storm",
        "alerts": [{"service": "brand-new-svc", "severity": "critical",
                    "metric": "error_rate_pct", "value": 9.9}],
    }
    pl = normalize(payload, force_format="generic", generic_seq=99)
    idb.ingest_incident(pl.incident_id, pl.onset_ts, pl.source, pl.title, pl.severity)
    idb.ingest_alert(pl.incident_id, "ALW-TEST-1", pl.onset_ts, "brand-new-svc",
                     "error_rate_pct", 9.9, "critical", "test")
    assert idb.service_exists("brand-new-svc")
    alert_rows = idb.get_alerts("WEB-TEST-1")
    assert [a["service"] for a in alert_rows] == ["brand-new-svc"]
    # regression: MERGE on a relationship pattern must not duplicate the node
    n = idb._db.execute(
        "MATCH (s:Service {name: 'brand-new-svc'}) RETURN count(s) AS n"
    ).fetchone()["n"]
    assert n == 1, "service node must be created exactly once"


def test_ingest_deploy_dedupes(idb):
    created = idb.ingest_deploy("CHG-DUP-1", "2026-12-10T08:55:00Z", "payments-svc",
                                "ci", "config_change", "dup test", "high")
    created2 = idb.ingest_deploy("CHG-DUP-1", "2026-12-10T08:55:00Z", "payments-svc",
                                 "ci", "config_change", "dup test", "high")
    assert created and not created2
    rows = [r for r in idb.get_deploys("2026-12-10T08:00:00Z", "2026-12-10T09:30:00Z")
            if r["change_id"] == "CHG-DUP-1"]
    assert len(rows) == 1
