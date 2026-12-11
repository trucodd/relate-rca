"""Real-world engineering importers into the embedded Relate graph.

Turns external engineering artifacts directly into (:Service)-[:CALLS]->(:Service),
(:Deploy)-[:SHIPPED]->(:Service), and (:Incident)-[:HAS_ALERT|:HAS_LOG]->(...)
nodes in the SAME `.rl` file:

  1. OpenTelemetry (OTLP JSON traces) -> infers service call graph + error incidents
  2. Docker Compose / K8s manifest    -> imports service topology & dependencies
  3. GitHub push / commits JSON       -> imports recent commits as (:Deploy) nodes
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from rca_agent.store.graph import RelateGraph
from rca_agent.utils import now_iso


class ImportError_(ValueError):
    """Raised when an imported payload cannot be parsed."""


def _otel_attr(attrs: list[dict], key: str, default: str = "") -> str:
    for a in attrs or []:
        if a.get("key") == key:
            val = a.get("value") or {}
            return str(
                val.get("stringValue")
                or val.get("intValue")
                or val.get("boolValue")
                or default
            )
    return default


def import_otel_traces(
    db: RelateGraph,
    payload: dict,
    create_incident_on_error: bool = True,
    onset_ts: Optional[str] = None,
) -> dict:
    """Parse OTLP JSON (`resourceSpans`) -> upsert (:Service)-[:CALLS]->(:Service)
    edges from cross-service parent/child spans, and optionally create an
    (:Incident) when error spans are present.

    `onset_ts` pins the incident/alert/log timestamps (ISO8601, e.g. to align
    a replayed trace with the deploy history); default is now."""
    resource_spans = payload.get("resourceSpans")
    if not isinstance(resource_spans, list) or not resource_spans:
        raise ImportError_("Expected OTLP JSON with non-empty 'resourceSpans' list")

    span_service: dict[str, str] = {}
    spans_flat: list[dict] = []

    for rs in resource_spans:
        r_attrs = (rs.get("resource") or {}).get("attributes") or []
        svc = _otel_attr(r_attrs, "service.name") or "unknown-service"
        for ss in rs.get("scopeSpans") or rs.get("instrumentationLibrarySpans") or []:
            for sp in ss.get("spans") or []:
                sid = str(sp.get("spanId") or "")
                if sid:
                    span_service[sid] = svc
                spans_flat.append({"service": svc, "span": sp})

    edges_added: list[tuple[str, str]] = []
    error_spans: list[dict] = []

    for item in spans_flat:
        callee = item["service"]
        sp = item["span"]
        parent_id = str(sp.get("parentSpanId") or "")
        if parent_id and parent_id in span_service:
            caller = span_service[parent_id]
            if caller != callee:
                db.upsert_service_edge(caller, callee, kind="sync", criticality=0.8)
                if (caller, callee) not in edges_added:
                    edges_added.append((caller, callee))
        status = sp.get("status") or {}
        code = status.get("code")
        if code in (2, "STATUS_CODE_ERROR", "ERROR"):
            error_spans.append({
                "service": callee,
                "name": sp.get("name", "span"),
                "message": status.get("message") or f"OTel error span: {sp.get('name', 'op')}",
            })

    incident_id: Optional[str] = None
    if create_incident_on_error and error_spans:
        seq = db.next_seq("OTEL-", "Incident", "incident_id")
        incident_id = f"OTEL-{seq:04d}"
        ts = onset_ts or now_iso()
        db.ingest_incident(
            incident_id=incident_id,
            onset_ts=ts,
            source="opentelemetry",
            title=f"OTel trace error burst ({len(error_spans)} failing span(s))",
            severity="high",
        )
        seen_svc: set[str] = set()
        for idx, err in enumerate(error_spans, start=1):
            svc = err["service"]
            if svc not in seen_svc:
                seen_svc.add(svc)
                db.ingest_alert(
                    incident_id=incident_id,
                    alert_id=f"ALOT-{seq:04d}-{idx}",
                    ts=ts,
                    service=svc,
                    metric="otel_error_spans",
                    value=1.0,
                    severity="critical" if idx == 1 else "high",
                    message=err["message"],
                )
            db.ingest_log(
                incident_id=incident_id,
                log_id=f"LGOT-{seq:04d}-{idx}",
                ts=ts,
                service=svc,
                level="ERROR",
                message=f"[{err['name']}] {err['message']}",
            )

    return {
        "source": "opentelemetry",
        "services_seen": sorted(set(span_service.values())),
        "edges_upserted": [{"from": a, "to": b} for a, b in edges_added],
        "error_spans": len(error_spans),
        "incident_id": incident_id,
    }


def _parse_simple_compose_yaml(text: str) -> dict:
    """Lightweight parser for docker-compose.yml `services` + `depends_on`
    without requiring PyYAML."""
    services: dict[str, dict] = {}
    in_services = False
    current_svc: Optional[str] = None
    in_depends = False

    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        stripped = raw.strip()
        if indent == 0:
            in_services = stripped.startswith("services:")
            current_svc = None
            in_depends = False
            continue
        if not in_services:
            continue
        if indent == 2 and stripped.endswith(":"):
            current_svc = stripped[:-1].strip()
            services[current_svc] = {"depends_on": []}
            in_depends = False
        elif current_svc and indent == 4:
            in_depends = stripped.startswith("depends_on:")
        elif current_svc and in_depends and indent >= 6:
            if stripped.startswith("- "):
                dep = stripped[2:].strip().strip("\"'").split(":", 1)[0].strip().strip("\"'")
                if dep:
                    services[current_svc]["depends_on"].append(dep)
            elif stripped.endswith(":"):
                dep = stripped[:-1].strip().strip("\"'")
                if dep:
                    services[current_svc]["depends_on"].append(dep)
            elif stripped.endswith("}") and ":" in stripped:
                # long-form map entries: kafka: {} or kafka: {condition: service_healthy}
                dep = stripped.split(":", 1)[0].strip().strip("\"'")
                if dep:
                    services[current_svc]["depends_on"].append(dep)
    return {"services": services}


def import_compose(db: RelateGraph, payload: Any) -> dict:
    """Import a docker-compose dict or YAML string into (:Service)-[:CALLS]->(:Service)."""
    if isinstance(payload, str):
        stripped = payload.strip()
        if stripped.startswith("{"):
            data = json.loads(stripped)
        else:
            data = _parse_simple_compose_yaml(stripped)
    elif isinstance(payload, dict):
        data = payload
    else:
        raise ImportError_("Compose payload must be a JSON/YAML string or dict")

    services = data.get("services")
    if not isinstance(services, dict) or not services:
        raise ImportError_("Compose payload must contain a non-empty 'services' mapping")

    edges_added: list[dict] = []
    for svc_name, cfg in services.items():
        if not db.service_exists(svc_name):
            db.upsert_ingested_service(svc_name)
        deps = (cfg or {}).get("depends_on") or []
        if isinstance(deps, dict):
            deps = list(deps.keys())
        for dep in deps:
            db.upsert_service_edge(str(svc_name), str(dep), kind="sync", criticality=0.8)
            edges_added.append({"from": str(svc_name), "to": str(dep)})

    return {
        "source": "docker-compose",
        "services": sorted(services.keys()),
        "edges_upserted": edges_added,
    }


_SRC_COMPONENT_RE = re.compile(r"\bsrc-([a-z0-9][a-z0-9_-]*)", re.I)
_SCOPE_RE = re.compile(r"^\w+\(([\w.-]+)\)")


def _commit_service(db: RelateGraph, msg: str, default: str) -> str:
    """Map a commit message to a real service when possible.

    Renovate-style dependency bumps (`fix(deps): update src-quote (#4494)`)
    name the touched component in two places: an explicit `src-<name>` token,
    or a conventional-commit scope `fix(<name>):`. The mapping is applied only
    when that service already exists in the graph (i.e. the compose topology
    was imported first), so unrelated scopes like `deps` or `ci` never create
    phantom services - they fall back to the payload's default service name.
    """
    match = _SRC_COMPONENT_RE.search(msg)
    candidate = match.group(1).strip("-_").lower() if match else ""
    if not candidate:
        scope_match = _SCOPE_RE.match(msg)
        candidate = scope_match.group(1).lower() if scope_match else ""
    if candidate and db.service_exists(candidate):
        return candidate
    return default


def import_github_commits(db: RelateGraph, payload: dict) -> dict:
    """Import a GitHub push webhook (`commits`) or `{service, commits}` payload
    as (:Deploy)-[:SHIPPED]->(:Service) nodes."""
    commits = payload.get("commits")
    if not isinstance(commits, list) or not commits:
        raise ImportError_("Expected GitHub payload with non-empty 'commits' list")

    default_svc = (
        payload.get("service")
        or (payload.get("repository") or {}).get("name")
        or "payments-svc"
    )
    imported: list[dict] = []
    for c in commits:
        sha = str(c.get("id") or c.get("sha") or "")[:8] or f"GH-{db.next_seq('GH-', 'Deploy', 'change_id'):04d}"
        change_id = f"GH-{sha}" if not sha.startswith("GH-") else sha
        raw_msg = str(c.get("message") or "GitHub commit deploy").splitlines()[0]
        svc = str(c.get("service") or _commit_service(db, raw_msg, default_svc))
        if not db.service_exists(svc):
            db.upsert_ingested_service(svc)
        ts = str(c.get("timestamp") or c.get("ts") or now_iso())
        author_raw = c.get("author") or "github-bot"
        author = str(author_raw.get("name") if isinstance(author_raw, dict) else author_raw) or "github-bot"
        msg = raw_msg[:180]
        ctype = "config_change" if re.search(r"config|pool|env|timeout|limit", msg, re.I) else "code_release"
        db.ingest_deploy(
            change_id=change_id,
            service=svc,
            ts=ts,
            author=author,
            change_type=ctype,
            description=msg,
            risk="high" if ctype == "config_change" else "medium",
        )
        imported.append({"change_id": change_id, "service": svc, "change_type": ctype, "description": msg})

    return {"source": "github", "deploys_imported": imported, "count": len(imported)}


def sample_import(kind: str) -> Any:
    """Ready-to-run sample payloads for OTel, Compose, and GitHub imports."""
    if kind == "otel":
        return {
            "resourceSpans": [
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "edge-proxy"}}]},
                    "scopeSpans": [{"spans": [{"spanId": "sp-1", "name": "HTTP POST /checkout", "status": {"code": 2, "message": "upstream 504 timeout"}}]}],
                },
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout-svc"}}]},
                    "scopeSpans": [{"spans": [{"spanId": "sp-2", "parentSpanId": "sp-1", "name": "chargeOrder", "status": {"code": 2, "message": "payments-svc pool exhausted"}}]}],
                },
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "payments-svc"}}]},
                    "scopeSpans": [{"spans": [{"spanId": "sp-3", "parentSpanId": "sp-2", "name": "acquireConnection", "status": {"code": 2, "message": "HikariPool-1 connection timeout after 27000ms"}}]}],
                },
            ]
        }
    if kind == "compose":
        return (
            "services:\n"
            "  edge-proxy:\n"
            "    depends_on:\n"
            "      - api-gateway\n"
            "  api-gateway:\n"
            "    depends_on:\n"
            "      - checkout-svc\n"
            "  checkout-svc:\n"
            "    depends_on:\n"
            "      - payments-svc\n"
        )
    if kind == "github":
        return {
            "repository": {"name": "payments-svc"},
            "commits": [
                {
                    "id": "9f3a12bc",
                    "message": "chore(config): tune HikariCP pool max size to 10",
                    "timestamp": now_iso(),
                    "author": {"name": "daniel.okafor"},
                }
            ],
        }
    raise ImportError_(f"Unknown import sample kind: {kind}")
