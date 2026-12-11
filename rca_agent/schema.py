"""Domain models. Everything that flows between world, stores, agent and evals."""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, Field


class Team(BaseModel):
    name: str
    on_call: str


class ServiceInfo(BaseModel):
    name: str
    kind: str = "internal"  # internal | external (SaaS / shared infra)
    team: str = "external"
    tier: str = "medium"  # critical | high | medium | low
    slo_p99_ms: int = 500


class DependencyEdge(BaseModel):
    from_service: str  # caller: "from depends on to"
    to_service: str
    kind: str = "sync"  # sync | async
    criticality: float = 0.5  # 0..1, how much the caller hurts when this breaks


class DeployRecord(BaseModel):
    change_id: str
    service: str
    ts: str  # ISO UTC
    author: str
    change_type: str  # code_release | config_change | dependency_upgrade | migration | infra_change
    description: str
    risk: str = "medium"


class AlertRecord(BaseModel):
    incident_id: str
    ts: str
    service: str
    metric: str  # p99_latency_ms | error_rate_pct
    value: float
    severity: str  # critical | high | medium | low
    message: str


class LogLine(BaseModel):
    id: int
    incident_id: str
    ts: str
    service: str
    level: str  # INFO | WARN | ERROR
    message: str


class GroundTruth(BaseModel):
    root_cause_service: str
    change_id: str
    change_type: str
    propagation_path: list[str] = Field(default_factory=list)  # root -> ... -> loudest caller


class IncidentSpec(BaseModel):
    incident_id: str
    onset_ts: str
    ground_truth: GroundTruth
    showcase: bool = False


class RCAResult(BaseModel):
    root_cause_service: str
    change_id: str = ""
    change_type: str = ""
    confidence: float = 0.0
    evidence_path: list[str] = Field(default_factory=list)  # symptom -> ... -> root, graph path
    key_log_lines: list[str] = Field(default_factory=list)
    blast_radius: list[str] = Field(default_factory=list)  # upstream affected services
    remediation: str = ""
    reasoning: str = ""
    mode: str = "heuristic"  # llm | heuristic


class TraceStep(BaseModel):
    node: str
    message: str
    tool_calls: list[str] = Field(default_factory=list)
    detail: Optional[dict[str, Any]] = None


class Prediction(BaseModel):
    """What any predictor (agent or baseline) returns for one incident."""

    incident_id: str
    predicted_service: str
    predicted_change_id: str = ""
    rationale: str = ""
    retrieved: list[str] = Field(default_factory=list)  # baseline only: evidence snippets
    tool_calls: int = 0  # agent only
    steps: int = 0  # agent only


class EvalRow(BaseModel):
    predictor: str  # graph-agent | naive-rag
    incident_id: str
    predicted_service: str
    ground_truth_service: str
    service_correct: bool
    change_correct: bool
    tool_calls: int = 0
    steps: int = 0
    seconds: float = 0.0


class EvalSummary(BaseModel):
    predictor: str
    n: int
    service_accuracy: float
    change_accuracy: float
    mean_tool_calls: float
    mean_steps: float = 0.0
    mean_seconds: float
    rows: list[EvalRow]
