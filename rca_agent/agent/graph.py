"""The RCA agent as an explicit LangGraph state machine:

    START -> triage -> localize -> correlate -> verify -> remember -> report -> END

The 'remember' node is what makes this an *agent-native* project: after every
solved incident the agent writes a Case node (blame + evidence) into the SAME
embedded Relate store that holds the world - and later incidents consult that
memory via the recall_past_incidents tool / heuristic precedent bonus.

Two interchangeable brains:
  * LLM brain        - real tool-calling chat model (OpenAI-compatible API)
  * heuristic brain  - deterministic graph walk (zero cost, used in dry-runs,
                       tests, and as per-node fallback when an LLM reply fails)

Every node appends a TraceStep so demos can narrate the walk live.
"""

from __future__ import annotations

import json
from typing import Any, Iterator, Optional

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from rca_agent.agent.heuristic import (
    heuristic_correlate,
    heuristic_localize,
    heuristic_triage,
    heuristic_verify,
)
from rca_agent.agent.postmortem import render_postmortem
from rca_agent.agent.prompts import (
    CORRELATE_SYSTEM,
    LOCALIZE_SYSTEM,
    REPORT_SYSTEM,
    TRIAGE_SYSTEM,
    VERIFY_SYSTEM,
)
from rca_agent.agent.state import RCAState
from rca_agent.agent.tools import build_tools
from rca_agent.schema import RCAResult, TraceStep
from rca_agent.store.graph import RelateGraph
from rca_agent.utils import extract_json

MAX_TOOL_ROUNDS = 4


class _LlmResult:
    def __init__(self, payload: Any = None, text: str = "", tool_calls: int = 0):
        self.payload = payload
        self.text = text
        self.tool_calls = tool_calls


def _run_llm(chat_model, system: str, human: str, tools=None) -> _LlmResult:
    """One LLM exchange with an optional tool loop. Returns parsed JSON payload
    (raises nothing - callers decide the fallback) plus final text."""
    messages: list = [SystemMessage(content=system), HumanMessage(content=human)]
    by_name = {t.name: t for t in (tools or [])}
    bound = chat_model.bind_tools(tools) if tools else chat_model
    n_calls = 0
    for _round in range(MAX_TOOL_ROUNDS if tools else 1):
        ai = bound.invoke(messages)
        messages.append(ai)
        calls = getattr(ai, "tool_calls", None) or []
        if calls:
            n_calls += len(calls)
            for tc in calls:
                fn = by_name.get(tc["name"])
                if fn is None:
                    content = json.dumps({"error": f"unknown tool {tc['name']}"})
                else:
                    try:
                        content = fn.invoke(tc["args"])
                    except Exception as exc:  # tools must never crash the loop
                        content = json.dumps({"error": f"{type(exc).__name__}: {exc}"})
                messages.append(ToolMessage(content=str(content), tool_call_id=tc["id"]))
            continue
        text = ai.content if isinstance(ai.content, str) else "".join(map(str, ai.content or []))
        payload = extract_json(text) if "{" in text else None
        return _LlmResult(payload=payload, text=text, tool_calls=n_calls)
    return _LlmResult(payload=None, text="", tool_calls=n_calls)


def _tools_for(db: RelateGraph, state: RCAState, names: list[str]):
    all_tools = build_tools(db, state["incident_id"], state["onset_ts"])
    return [t for t in all_tools if t.name in names]


class RCAAgent:
    """Compile once, run per incident."""

    def __init__(self, chat_model, db: RelateGraph, write_memory: bool = True):
        self.chat_model = chat_model
        self.db = db
        self.write_memory = write_memory
        self.brain = "llm" if chat_model is not None else "heuristic"
        self.compiled = self._build()

    # ---------------- nodes ---------------- #
    def _node_triage(self, state: RCAState) -> dict:
        alerts = state["alerts"]
        fallbacks = list(state.get("llm_fallbacks", []))
        used = "heuristic"
        triage = None
        if self.chat_model is not None:
            payload = {
                "incident_id": state["incident_id"],
                "onset_ts": state["onset_ts"],
                "alerts": [
                    {k: a[k] for k in ("ts", "service", "metric", "value", "severity")}
                    for a in alerts[:40]
                ],
            }
            res = _run_llm(self.chat_model, TRIAGE_SYSTEM, json.dumps(payload))
            triage = res.payload
            if triage:
                used = "llm"
        if not triage or not triage.get("primary_symptom_service"):
            triage = heuristic_triage(alerts)
            if self.chat_model is not None:
                fallbacks.append("triage")
                used = "heuristic"
        msg = (
            f"Primary symptom: {triage['primary_symptom_service']} "
            f"({triage.get('severity', 'SEV2')}); loud: "
            f"{', '.join(triage.get('loud_services', [])[:4])} [{used}]"
        )
        trace = TraceStep(node="triage", message=msg, detail=triage)
        return {
            "triage": triage,
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
            "llm_fallbacks": fallbacks,
        }

    def _node_localize(self, state: RCAState) -> dict:
        fallbacks = list(state.get("llm_fallbacks", []))
        used = "heuristic"
        n_calls = 0
        candidates = None
        if self.chat_model is not None:
            triage = state["triage"]
            human = json.dumps({
                "onset_ts": state["onset_ts"],
                "primary_symptom_service": triage.get("primary_symptom_service"),
                "loud_services": triage.get("loud_services"),
                "summary": triage.get("summary"),
            })
            tools = _tools_for(
                self.db, state,
                ["get_all_services", "get_service_info", "get_callers", "get_dependencies",
                 "find_shared_dependencies", "list_alerting_services", "find_dependency_path",
                 "recall_past_incidents"],
            )
            res = _run_llm(self.chat_model, LOCALIZE_SYSTEM, human, tools=tools)
            n_calls = res.tool_calls
            candidates = (res.payload or {}).get("candidates")
            if candidates:
                used = "llm"
        if not candidates:
            candidates = heuristic_localize(self.db, state["triage"])
            if self.chat_model is not None:
                fallbacks.append("localize")
                used = "heuristic"
        names = [c["service"] for c in candidates][:8]
        msg = f"{len(candidates)} candidates: {', '.join(names)} [{used}]"
        trace = TraceStep(node="localize", message=msg, tool_calls=[f"{n_calls} tool calls"] if n_calls else [])
        return {
            "candidates": candidates,
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
            "tool_calls": state.get("tool_calls", 0) + n_calls,
            "llm_fallbacks": fallbacks,
        }

    def _node_correlate(self, state: RCAState) -> dict:
        fallbacks = list(state.get("llm_fallbacks", []))
        used = "heuristic"
        n_calls = 0
        hypotheses = None
        if self.chat_model is not None:
            human = json.dumps({
                "onset_ts": state["onset_ts"],
                "candidates": state["candidates"],
            })
            tools = _tools_for(
                self.db, state,
                ["get_recent_deploys", "get_service_info", "get_callers",
                 "list_alerting_services", "recall_past_incidents"],
            )
            res = _run_llm(self.chat_model, CORRELATE_SYSTEM, human, tools=tools)
            n_calls = res.tool_calls
            hypotheses = (res.payload or {}).get("hypotheses")
            if hypotheses:
                used = "llm"
        if not hypotheses:
            hypotheses = heuristic_correlate(self.db, state["onset_ts"], state["candidates"])
            if self.chat_model is not None:
                fallbacks.append("correlate")
                used = "heuristic"
        top = ", ".join(
            f"{h['change_id']}@{h['service']}({h['change_type']})" for h in hypotheses[:4]
        )
        msg = f"{len(hypotheses)} deploy hypotheses; top: {top} [{used}]"
        trace = TraceStep(node="correlate", message=msg, tool_calls=[f"{n_calls} tool calls"] if n_calls else [])
        return {
            "hypotheses": hypotheses,
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
            "tool_calls": state.get("tool_calls", 0) + n_calls,
            "llm_fallbacks": fallbacks,
        }

    def _node_verify(self, state: RCAState) -> dict:
        fallbacks = list(state.get("llm_fallbacks", []))
        used = "heuristic"
        n_calls = 0
        result = None
        if self.chat_model is not None:
            human = json.dumps({
                "onset_ts": state["onset_ts"],
                "primary_symptom_service": state["triage"].get("primary_symptom_service"),
                "hypotheses": state["hypotheses"][:8],
            })
            tools = _tools_for(
                self.db, state,
                ["search_logs", "find_dependency_path", "get_recent_deploys",
                 "get_dependencies", "find_shared_dependencies", "recall_past_incidents"],
            )
            res = _run_llm(self.chat_model, VERIFY_SYSTEM, human, tools=tools)
            n_calls = res.tool_calls
            if res.payload and res.payload.get("root_cause_service"):
                result = RCAResult(
                    root_cause_service=res.payload["root_cause_service"],
                    change_id=str(res.payload.get("change_id", "")),
                    change_type=str(res.payload.get("change_type", "")),
                    confidence=float(res.payload.get("confidence", 0.5) or 0.5),
                    evidence_path=[str(p) for p in res.payload.get("evidence_path", [])],
                    key_log_lines=[str(x) for x in res.payload.get("key_log_lines", [])][:3],
                    reasoning=str(res.payload.get("reasoning", "")),
                    mode="llm",
                )
                used = "llm"
        if result is None:
            result = heuristic_verify(self.db, state["incident_id"], state["triage"], state["hypotheses"])
            if self.chat_model is not None:
                fallbacks.append("verify")
                used = "heuristic"
        msg = (
            f"Root cause: {result.root_cause_service} via {result.change_id or 'N/A'} "
            f"({result.change_type or 'unknown'}) | path: {' -> '.join(result.evidence_path)} [{used}]"
        )
        trace = TraceStep(node="verify", message=msg, tool_calls=[f"{n_calls} tool calls"] if n_calls else [])
        return {
            "result": result.model_dump(),
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
            "tool_calls": state.get("tool_calls", 0) + n_calls,
            "llm_fallbacks": fallbacks,
        }

    def _node_remember(self, state: RCAState) -> dict:
        """Write the solved case into the agent's memory (same Relate store)."""
        result = state.get("result") or {}
        case: Optional[dict] = None
        if self.write_memory and result.get("root_cause_service"):
            case = self.db.remember_case(result, state["incident_id"], state["onset_ts"], self.brain)
        precedents = self.db.recall_cases(
            service=result.get("root_cause_service"), exclude_incident=state["incident_id"], limit=3, verified_only=True
        )
        total = self.db.case_count()
        if not self.write_memory:
            msg = "memory OFF (cold eval mode) - no Case written"
        elif case:
            msg = (
                f"Memory written: Case({state['incident_id']} -> {case['root_cause_service']}, "
                f"{case['change_id'] or 'N/A'}); store now holds {total} case(s); "
                f"{len(precedents)} earlier case(s) blame the same service"
            )
        else:
            msg = "nothing to remember (no verdict)"
        trace = TraceStep(node="remember", message=msg, detail=case)
        return {
            "remembered": case,
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
        }

    def _node_report(self, state: RCAState) -> dict:
        md = None
        if self.chat_model is not None:
            human = json.dumps({
                "incident_id": state["incident_id"],
                "onset_ts": state["onset_ts"],
                "triage": state["triage"],
                "verified_result": state["result"],
            })
            res = _run_llm(self.chat_model, REPORT_SYSTEM, human)
            if res.text and len(res.text) > 200:
                md = res.text
        if md is None:
            md = render_postmortem(state["result"], state["triage"], state["incident_id"], state["onset_ts"])
        msg = f"Postmortem drafted ({len(md.split())} words)"
        trace = TraceStep(node="report", message=msg)
        return {
            "postmortem_md": md,
            "trace": state.get("trace", []) + [trace.model_dump()],
            "steps": state.get("steps", 0) + 1,
        }

    # ---------------- graph ---------------- #
    def _build(self):
        g = StateGraph(RCAState)
        g.add_node("triage", self._node_triage)
        g.add_node("localize", self._node_localize)
        g.add_node("correlate", self._node_correlate)
        g.add_node("verify", self._node_verify)
        g.add_node("remember", self._node_remember)
        g.add_node("report", self._node_report)
        g.add_edge(START, "triage")
        g.add_edge("triage", "localize")
        g.add_edge("localize", "correlate")
        g.add_edge("correlate", "verify")
        g.add_edge("verify", "remember")
        g.add_edge("remember", "report")
        g.add_edge("report", END)
        return g.compile()

    # ---------------- public API ---------------- #
    def init_state(self, incident_id: str) -> RCAState:
        incident = self.db.get_incident(incident_id)
        return {
            "incident_id": incident_id,
            "onset_ts": incident["onset_ts"],
            "brain": self.brain,
            "alerts": self.db.get_alerts(incident_id),
            "trace": [],
            "tool_calls": 0,
            "steps": 0,
            "llm_fallbacks": [],
        }

    def run(self, incident_id: str) -> RCAState:
        return self.compiled.invoke(self.init_state(incident_id))

    def stream_run(self, incident_id: str) -> Iterator[dict]:
        """Yield per-node updates so demos can narrate the walk live."""
        yield from self.compiled.stream(self.init_state(incident_id), stream_mode="updates")


def make_rca_agent(chat_model, db: RelateGraph, write_memory: bool = True) -> RCAAgent:
    return RCAAgent(chat_model, db, write_memory=write_memory)
