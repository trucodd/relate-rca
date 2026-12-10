"""Live alert ingestion: turn monitoring webhooks into graph events.

The simulated world ships canned incidents; production RCA starts when an
alert actually fires. This module normalizes three webhook families into one
shape the store can write:

    pagerduty  - PD Webhook v2 envelope: {"messages": [{"event_type": ..., "data": {"incident": {...}}}]}
    datadog    - DD webhook payload: {"alert_type", "title", "priority", "tags": [...], "date_happened", ...}
    generic    - this repo's own format: {"incident_id", "onset_ts", "alerts": [...], "deploys": [...]}

Every normalizer returns an :class:`IngestPayload` with alerts (and optional
change events) already mapped to service names. Service names that the world
does not know yet are tolerated: the store upserts them as external nodes, so
topology walks keep working.

Design note: webhooks carry observations, never verdicts. Ground truth for
ingested incidents stays empty in the store - the agent's answer lives on the
audit Run node, so judges can tell "known truth" from "agent claim".
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


class IngestError(ValueError):
    """Raised when a webhook payload cannot be understood."""


@dataclass
class IngestPayload:
    source: str                      # pagerduty | datadog | generic
    incident_id: str
    title: str
    onset_ts: str                    # ISO UTC
    severity: str                    # critical | high | medium | low
    alerts: list[dict] = field(default_factory=list)   # ts, service, metric, value, severity, message
    deploys: list[dict] = field(default_factory=list)  # change_id, ts, service, author, change_type, description, risk


SEVERITY_MAP_PD = {"critical": "critical", "high": "high", "medium": "medium", "low": "low"}
SEVERITY_MAP_DD = {"p1": "critical", "p2": "high", "p3": "medium", "p4": "low"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def epoch_to_iso(epoch) -> str:
    try:
        return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OSError):
        return utc_now_iso()


def _clean_service(name: Optional[str]) -> str:
    name = (name or "").strip()
    if not name:
        return ""
    # monitoring tools use different separators: "checkout-svc", "checkout_svc", "checkout.svc"
    return re.sub(r"[\s_]+", "-", name).lower()


def detect_format(payload: dict) -> str:
    if not isinstance(payload, dict):
        raise IngestError("payload must be a JSON object")
    if "messages" in payload:
        return "pagerduty"
    if "alert_type" in payload or "transition" in payload and "tags" in payload:
        return "datadog"
    if "alerts" in payload or "deploys" in payload or "service" in payload:
        return "generic"
    raise IngestError(
        "unrecognized webhook payload: expected pagerduty (messages[]), "
        "datadog (alert_type/tags) or generic (alerts[]/deploys[])"
    )


# --------------------------------------------------------------------------- #
# PagerDuty Webhook v2                                                        #
# --------------------------------------------------------------------------- #
def normalize_pagerduty(payload: dict, fallback_id_seed: str = "PD") -> IngestPayload:
    messages = payload.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise IngestError("pagerduty payload has no messages[]")
    alerts: list[dict] = []
    incident_id, title, onset, worst = "", "", "", "low"
    for msg in messages:
        data = (msg or {}).get("data") or {}
        inc = data.get("incident") or {}
        if not isinstance(inc, dict):
            continue
        incident_id = incident_id or str(inc.get("id") or inc.get("incident_number") or "")
        title = title or str(inc.get("title") or "")
        onset = onset or str(inc.get("created_at") or inc.get("last_status_change_at") or "")
        urgency = str(inc.get("urgency") or "high").lower()
        sev = SEVERITY_MAP_PD.get(urgency, "high")
        if "critical" in title.lower():
            sev = "critical"
        if SEVERITY_ORDER.get(sev, 0) > SEVERITY_ORDER.get(worst, 0):
            worst = sev
        body = inc.get("body") or {}
        details = str(body.get("details") or body or "") if not isinstance(body, str) else body
        services: list[str] = []
        svc_obj = inc.get("service") or {}
        if isinstance(svc_obj, dict) and svc_obj.get("name"):
            services.append(str(svc_obj["name"]))
        for impacted in inc.get("impacted_services") or []:
            if isinstance(impacted, dict) and impacted.get("name"):
                services.append(str(impacted["name"]))
        if not services:
            # last resort: "checkout-svc is paging" inside the title
            m = re.search(r"([a-z0-9]+-svc)", title.lower())
            if m:
                services.append(m.group(1))
        for svc in services or ["unknown-svc"]:
            alerts.append({
                "ts": onset or utc_now_iso(),
                "service": _clean_service(svc),
                "metric": "error_rate_pct",
                "value": 99.9,
                "severity": sev,
                "message": title or details[:120] or "PagerDuty incident triggered",
            })
    if not incident_id:
        incident_id = hashlib.sha1(fallback_id_seed.encode()).hexdigest()[:8].upper()
    return IngestPayload(
        source="pagerduty",
        incident_id=f"PD-{incident_id}" if not str(incident_id).startswith("PD-") else str(incident_id),
        title=title or "PagerDuty paging event",
        onset_ts=onset or utc_now_iso(),
        severity=worst,
        alerts=alerts,
    )


# --------------------------------------------------------------------------- #
# Datadog webhook                                                             #
# --------------------------------------------------------------------------- #
def normalize_datadog(payload: dict) -> IngestPayload:
    tags = payload.get("tags") or []
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.split(",") if t.strip()]
    tagmap: dict[str, str] = {}
    for t in tags:
        if isinstance(t, str) and ":" in t:
            k, v = t.split(":", 1)
            tagmap[k.strip().lower()] = v.strip()
    title = str(payload.get("title") or payload.get("event_title") or "Datadog alert")
    text = str(payload.get("text") or "")
    priority = str(payload.get("priority") or "P3").lower()
    sev = SEVERITY_MAP_DD.get(priority, "medium")
    if str(payload.get("transition") or "").lower() in {"triggered", "trigger"} and sev == "medium":
        sev = "medium"
    service = _clean_service(tagmap.get("service") or tagmap.get("service_name"))
    if not service:
        m = re.search(r"([a-z0-9]+-svc)", title.lower() + " " + text.lower())
        service = m.group(1) if m else "unknown-svc"
    metric = tagmap.get("metric") or ("p99_latency_ms" if "latency" in (title + text).lower() else "error_rate_pct")
    try:
        value = float(tagmap.get("value", 0.0))
    except ValueError:
        value = 0.0
    onset = epoch_to_iso(payload.get("date_happened")) if payload.get("date_happened") else utc_now_iso()
    aggreg = str(payload.get("aggreg_key") or "")
    if not aggreg:
        aggreg = hashlib.sha1(title.encode()).hexdigest()[:10]
    incident_id = f"DD-{aggreg.upper()}"
    alert = {
        "ts": onset,
        "service": service,
        "metric": metric,
        "value": value,
        "severity": sev,
        "message": (title + (" | " + text[:140] if text else ""))[:200],
    }
    deploys: list[dict] = []
    # a DD monitor can be annotated with the change that likely fired it:
    if tagmap.get("change_id"):
        deploys.append({
            "change_id": tagmap["change_id"],
            "ts": onset,
            "service": service,
            "author": tagmap.get("author", "cd-pipeline"),
            "change_type": tagmap.get("change_type", "code_release"),
            "description": tagmap.get("change_desc", "annotated by monitor tags"),
            "risk": tagmap.get("change_risk", "medium"),
        })
    return IngestPayload(
        source="datadog", incident_id=incident_id, title=title,
        onset_ts=onset, severity=sev, alerts=[alert], deploys=deploys,
    )


# --------------------------------------------------------------------------- #
# Generic / this repo's own format (also used by the UI simulator)            #
# --------------------------------------------------------------------------- #
def normalize_generic(payload: dict, seq: int) -> IngestPayload:
    alerts_in = payload.get("alerts")
    single = payload.get("service")
    if not alerts_in and single:
        alerts_in = [{
            "service": single, "metric": payload.get("metric", "error_rate_pct"),
            "value": payload.get("value", 99.9), "severity": payload.get("severity", "high"),
            "message": payload.get("message", "ingested alert"),
        }]
    if not alerts_in or not isinstance(alerts_in, list):
        raise IngestError("generic payload needs alerts[] (or a single 'service')")
    onset = str(payload.get("onset_ts") or utc_now_iso())
    deploys_in = payload.get("deploys") or []
    alerts: list[dict] = []
    worst = "low"
    for a in alerts_in:
        svc = _clean_service(a.get("service"))
        if not svc:
            raise IngestError("alert without a service name cannot be routed to the topology")
        sev = str(a.get("severity") or "medium").lower()
        if SEVERITY_ORDER.get(sev, 0) > SEVERITY_ORDER.get(worst, 0):
            worst = sev
        alerts.append({
            "ts": str(a.get("ts") or onset),
            "service": svc,
            "metric": str(a.get("metric") or "error_rate_pct"),
            "value": float(a.get("value") or 0.0),
            "severity": sev,
            "message": str(a.get("message") or "ingested alert")[:200],
        })
    deploys: list[dict] = []
    for d in deploys_in:
        svc = _clean_service(d.get("service"))
        if not svc:
            continue
        deploys.append({
            "change_id": str(d.get("change_id") or f"CHG-W-{seq:04d}"),
            "ts": str(d.get("ts") or onset),
            "service": svc,
            "author": str(d.get("author") or "cd-pipeline"),
            "change_type": str(d.get("change_type") or "code_release"),
            "description": str(d.get("description") or "ingested change event")[:200],
            "risk": str(d.get("risk") or "medium"),
        })
    incident_id = str(payload.get("incident_id") or f"WEB-{seq:04d}")
    title = str(payload.get("title") or f"Live alert storm ({alerts[0]['service']} paging)")
    return IngestPayload(
        source="webhook", incident_id=incident_id, title=title,
        onset_ts=onset, severity=worst, alerts=alerts, deploys=deploys,
    )


SEVERITY_ORDER = {"low": 1, "medium": 2, "high": 3, "critical": 4}


def normalize(payload: dict, force_format: str = "auto", generic_seq: int = 1) -> IngestPayload:
    """Entry point: detect (or force) the format and return one IngestPayload."""
    fmt = force_format if force_format and force_format != "auto" else detect_format(payload)
    if fmt == "pagerduty":
        return normalize_pagerduty(payload)
    if fmt == "datadog":
        return normalize_datadog(payload)
    if fmt == "generic":
        return normalize_generic(payload, seq=generic_seq)
    raise IngestError(f"unknown format '{fmt}' (use auto, pagerduty, datadog or generic)")


# --------------------------------------------------------------------------- #
# Built-in sample payloads for the UI simulator and the docs                  #
# --------------------------------------------------------------------------- #
def sample_payload(kind: str) -> dict:
    now = utc_now_iso()
    if kind == "pagerduty":
        return {
            "messages": [
                {
                    "event_type": "incident.triggered",
                    "data": {
                        "incident": {
                            "id": "PDSAMPLE01",
                            "title": "CRITICAL: checkout-svc error rate breach",
                            "created_at": now,
                            "urgency": "high",
                            "status": "triggered",
                            "body": {"details": "error_rate_pct above 5% for 5 minutes"},
                            "service": {"name": "checkout-svc"},
                            "impacted_services": [{"name": "api-gateway"}],
                        }
                    },
                }
            ]
        }
    if kind == "datadog":
        return {
            "alert_type": "metric alert",
            "title": "[P1] checkout-svc p99 latency above threshold",
            "text": "p99 latency 4,120ms - monitor: checkout latency guardrail",
            "priority": "P1",
            "transition": "Triggered",
            "date_happened": int(datetime.now(timezone.utc).timestamp()),
            "tags": ["service:checkout-svc", "env:prod", "metric:p99_latency_ms", "value:4120"],
            "aggreg_key": "SAMPLEDD01",
        }
    # generic storm + the change event that caused it (realistic: CD webhook
    # fires seconds before the pager). This is the UI "simulate storm" button.
    return {
        "title": "Live paging storm: checkout + api-gateway",
        "onset_ts": now,
        "alerts": [
            {"service": "checkout-svc", "metric": "error_rate_pct", "value": 12.4,
             "severity": "critical", "message": "error rate 12.4% over 5m window"},
            {"service": "api-gateway", "metric": "p99_latency_ms", "value": 976,
             "severity": "high", "message": "upstream checkout latency SLO burn"},
        ],
        "deploys": [
            {"change_id": f"CHG-SIM-{now[11:16].replace(':', '')}", "ts": now,
             "service": "payments-svc", "author": "release-bot",
             "change_type": "config_change",
             "description": "retry budget reduced to 0 in checkout path",
             "risk": "high"},
        ],
    }
