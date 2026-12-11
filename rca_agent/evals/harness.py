"""Eval harness: run any predictor over the incident set and score it.

The ground truth was injected by the generator, so accuracy is a real number,
not a vibe. `evaluate_predictor` is predictor-agnostic: the graph agent and
the naive-RAG baseline go through the same scoring path.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from rca_agent.schema import EvalRow, EvalSummary, Prediction
from rca_agent.store.graph import RelateGraph


def evaluate_predictor(
    predictor: str,
    predict_fn: Callable[[str], Prediction],
    incident_ids: list[str],
    db: RelateGraph,
    quiet: bool = False,
) -> EvalSummary:
    rows: list[EvalRow] = []
    for iid in incident_ids:
        gt = db.get_incident(iid)["ground_truth"]
        t0 = time.time()
        pred = predict_fn(iid)
        elapsed = time.time() - t0
        row = EvalRow(
            predictor=predictor,
            incident_id=iid,
            predicted_service=pred.predicted_service,
            ground_truth_service=gt["root_cause_service"],
            service_correct=pred.predicted_service == gt["root_cause_service"],
            change_correct=bool(pred.predicted_change_id)
            and pred.predicted_change_id == gt["change_id"],
            tool_calls=getattr(pred, "tool_calls", 0),
            steps=getattr(pred, "steps", 0),
            seconds=round(elapsed, 2),
        )
        rows.append(row)
        if not quiet:
            mark = "OK  " if row.service_correct else "MISS"
            print(f"  [{mark}] {iid}  pred={pred.predicted_service:20s} truth={gt['root_cause_service']}")
    n = len(rows) or 1
    return EvalSummary(
        predictor=predictor,
        n=len(rows),
        service_accuracy=sum(r.service_correct for r in rows) / n,
        change_accuracy=sum(r.change_correct for r in rows) / n,
        mean_tool_calls=sum(r.tool_calls for r in rows) / n,
        mean_steps=sum(r.steps for r in rows) / n,
        mean_seconds=sum(r.seconds for r in rows) / n,
        rows=rows,
    )


def run_agent_eval(agent, incident_ids: list[str], db: RelateGraph, quiet: bool = False) -> EvalSummary:
    """agent: RCAAgent (LLM or heuristic brain). Memory-warm: cases accumulate
    across incidents while the eval runs. Correct diagnoses are auto-verified so
    only trusted memory is reused (mirrors the human confirm/override loop)."""

    def predict(iid: str) -> Prediction:
        state = agent.run(iid)
        result = state["result"] or {}
        pred = Prediction(
            incident_id=iid,
            predicted_service=result.get("root_cause_service", "unknown"),
            predicted_change_id=result.get("change_id", ""),
            rationale=result.get("reasoning", ""),
        )
        pred.tool_calls = state.get("tool_calls", 0)
        pred.steps = state.get("steps", 0)
        # Simulate human-in-the-loop: confirm correct cases into trusted memory;
        # leave wrong cases unverified so they cannot poison later incidents.
        if getattr(agent, "write_memory", False):
            gt = db.get_incident(iid)["ground_truth"]
            if pred.predicted_service == gt["root_cause_service"]:
                db.record_feedback(iid, confirmed=True, note="auto-verified (eval correct)")
        return pred

    return evaluate_predictor(f"graph-agent({agent.brain})", predict, incident_ids, db, quiet)


def run_baseline_eval(db: RelateGraph, incident_ids: list[str], quiet: bool = False) -> EvalSummary:
    from rca_agent.baseline.naive_rag import NaiveRAG

    rag = NaiveRAG(db)
    return evaluate_predictor("naive-rag", rag.predict, incident_ids, db, quiet)


def save_summary(summary: EvalSummary, data_dir: Path, tag: str) -> Path:
    out_dir = Path(data_dir) / "eval_results"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"eval_{tag}.json"
    path.write_text(json.dumps(summary.model_dump(), indent=2), encoding="utf-8")
    return path
