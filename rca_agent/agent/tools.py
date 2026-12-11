"""The agent's tool belt: typed, documented, backed by ONE embedded Relate store.

Every tool is a thin wrapper over Cypher against the same .rl file that holds
the topology, the deploys, the alerts, the logs - and the agent's own memory
of previously solved incidents.

The docstrings are part of the prompt surface - the LLM reads them to decide
what to call. Keep them precise about graph direction.
"""

from __future__ import annotations

import json
from typing import Annotated

from langchain_core.tools import BaseTool, tool

from rca_agent.store.graph import RelateGraph
from rca_agent.utils import shift


def build_tools(db: RelateGraph, incident_id: str, onset_ts: str) -> list[BaseTool]:
    @tool
    def get_all_services() -> str:
        """List every node in the service dependency graph: internal services
        and shared infra / external SaaS (redis-cache, kafka-bus, stripe-api, ...)."""
        return json.dumps(db.all_services())

    @tool
    def get_service_info(service_name: str) -> str:
        """Get one service's metadata: owning team, tier, SLO, internal vs external."""
        info = db.get_service(service_name)
        if not info:
            return json.dumps({"error": f"unknown service '{service_name}'", "hint": "call get_all_services first"})
        return json.dumps(info)

    @tool
    def get_callers(service_name: str) -> str:
        """UPSTREAM: list services that CALL this service. If this service slows
        down or errors, THESE callers show the symptoms. (a)-[:CALLS]->(b): a is a caller of b."""
        return json.dumps(db.upstream(service_name))

    @tool
    def get_dependencies(service_name: str) -> str:
        """DOWNSTREAM: list what this service depends on (calls). Root causes often
        live here: (a)-[:CALLS]->(b) means a depends on b, so b breaking hurts a."""
        return json.dumps(db.downstream(service_name))

    @tool
    def find_shared_dependencies(service_names: str) -> str:
        """Given comma-separated service names, find shared dependencies: nodes that
        2+ of them reach within 2 CALLS hops. Use when several services alert at once -
        a shared cache/bus/database is a prime root-cause suspect."""
        names = [n.strip() for n in service_names.split(",") if n.strip()]
        return json.dumps(db.shared_dependencies(names))

    @tool
    def find_dependency_path(from_service: str, to_service: str) -> str:
        """Shortest dependency path from one service to another along CALLS edges
        (each hop means 'depends on'). Use it to cite the propagation path from the
        symptom service down to the suspected root cause."""
        path = db.find_path(from_service, to_service)
        if not path:
            return json.dumps({"error": f"no dependency path from {from_service} to {to_service}"})
        return json.dumps({"path": path, "hops": len(path) - 1})

    @tool
    def get_recent_deploys(
        service_name: Annotated[str, "empty = all services in the window"],
        hours_back: Annotated[int, "how far before onset to look"] = 2,
    ) -> str:
        """Deploy history between (onset - hours_back) and onset + 10 minutes.
        A change shipped 15-60 min before onset is the leading suspect for an incident."""
        start = shift(onset_ts, -int(hours_back) * 60)
        end = shift(onset_ts, 10)
        service = (service_name or "").strip() or None
        rows = db.get_deploys(start, end, service=service)
        return json.dumps({
            "window": {"start": start, "end": end, "hours_back": hours_back},
            "deploys": rows,
        })

    @tool
    def list_alerting_services() -> str:
        """All services that fired alerts during the current incident, with counts
        by severity. The loud ones are victims; the quiet-but-degraded one is interesting."""
        alerts = db.get_alerts(incident_id)
        by_service: dict[str, dict] = {}
        for a in alerts:
            slot = by_service.setdefault(a["service"], {"alerts": 0, "max_severity": ""})
            slot["alerts"] += 1
            slot.setdefault("metrics", set()).add(a["metric"])
        for name, slot in by_service.items():
            slot["metrics"] = sorted(slot["metrics"])
        sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
        alerts_ranked = sorted(alerts, key=lambda a: -sev_rank.get(a["severity"], 0))
        loud = {a["service"] for a in alerts_ranked[:3]}
        for name, slot in by_service.items():
            slot["among_loudest"] = name in loud
        return json.dumps(by_service, sort_keys=True)

    @tool
    def search_logs(
        service_name: str = "",
        level: str = "",
        keyword: str = "",
        limit: int = 25,
    ) -> str:
        """Search log lines emitted during the current incident. Filter by service,
        level (INFO|WARN|ERROR) and/or a keyword substring of the message. Errors on
        the root-cause service usually show a distinctive burst."""
        rows = db.search_logs(
            incident_id,
            service=(service_name or "").strip() or None,
            level=(level or "").strip().upper() or None,
            keyword=(keyword or "").strip() or None,
            limit=int(limit),
        )
        return json.dumps({"count": len(rows), "lines": rows})

    @tool
    def recall_past_incidents(service_name: str = "", change_type: str = "") -> str:
        """Search YOUR OWN MEMORY of previously solved incidents (stored as Case
        nodes in this same graph). Pass a service name and/or a change type;
        returns past human-verified cases you blamed, with change ids and confidence.
        A service you blamed before deserves extra suspicion when the current
        incident shows matching evidence."""
        cases = db.recall_cases(
            service=(service_name or "").strip() or None,
            change_type=(change_type or "").strip() or None,
            exclude_incident=incident_id,
            limit=5,
            verified_only=True,
        )
        return json.dumps({"cases": cases, "total_cases_in_memory": db.case_count()})

    return [
        get_all_services,
        get_service_info,
        get_callers,
        get_dependencies,
        find_shared_dependencies,
        find_dependency_path,
        get_recent_deploys,
        list_alerting_services,
        search_logs,
        recall_past_incidents,
    ]
