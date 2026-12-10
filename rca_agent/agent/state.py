"""Shared agent state flowing through the LangGraph state machine."""

from __future__ import annotations

from typing import Any, Optional, TypedDict

from rca_agent.schema import RCAResult, TraceStep


class RCAState(TypedDict, total=False):
    # inputs
    incident_id: str
    onset_ts: str
    brain: str                     # "llm" | "heuristic"
    alerts: list[dict]
    # node outputs
    triage: dict                   # {primary_symptom_service, loud_services, summary, severity}
    candidates: list[dict]        # [{service, reason}]
    hypotheses: list[dict]        # [{service, change_id, change_type, description, ts, plausibility}]
    result: Optional[dict]        # RCAResult.model_dump() once verified
    remembered: Optional[dict]    # the Case the 'remember' node wrote to memory
    postmortem_md: str
    # bookkeeping
    trace: list[dict]              # TraceStep dicts, rendered by the demos
    tool_calls: int
    steps: int
    llm_fallbacks: list[str]       # nodes where LLM output failed and heuristics took over
