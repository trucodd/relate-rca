#!/usr/bin/env python3
"""Eval suite: memory-cold agent vs memory-warm agent vs naive-RAG baseline.

The interesting row is the difference between the first two: same brain,
same incidents, the only change is whether the agent can write and consult
Case nodes (its own memory) in the embedded Relate store.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse

from rich.console import Console
from rich.table import Table

from rca_agent.agent.graph import make_rca_agent
from rca_agent.config import settings
from rca_agent.evals.harness import run_agent_eval, run_baseline_eval, save_summary
from rca_agent.llm import make_chat_model
from rca_agent.store.graph import RelateGraph


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the RCA agent")
    parser.add_argument("--limit", type=int, default=0, help="evaluate only the first N incidents")
    parser.add_argument("--skip-baseline", action="store_true")
    parser.add_argument("--store", default=None,
                        help="Path to the .rl store (default: STORE_PATH or data/incident_world.rl)")
    args = parser.parse_args()

    console = Console()
    db = RelateGraph(Path(args.store).resolve() if args.store else settings.store_path)
    incident_ids = [i["incident_id"] for i in db.list_incidents()]
    if args.limit:
        incident_ids = incident_ids[: args.limit]
    console.print(f"[bold]Store:[/] {db.db_path}   [bold]Incidents:[/] {len(incident_ids)}")

    chat_model = make_chat_model(settings)
    tag = "heuristic" if chat_model is None else settings.llm_provider

    summaries = []

    # 1. memory-COLD: no writes, no recall - the classic pipeline.
    db.clear_memory()
    cold = make_rca_agent(chat_model, db, write_memory=False)
    s_cold = run_agent_eval(cold, incident_ids, db)
    save_summary(s_cold, settings.data_dir, f"agent_{tag}_cold")
    summaries.append(s_cold)

    # 2. memory-WARM: cases accumulate across incidents (the designed mode).
    db.clear_memory()
    warm = make_rca_agent(chat_model, db, write_memory=True)
    s_warm = run_agent_eval(warm, incident_ids, db)
    save_summary(s_warm, settings.data_dir, f"agent_{tag}_warm")
    summaries.append(s_warm)

    # 3. the villain.
    if not args.skip_baseline:
        s_rag = run_baseline_eval(db, incident_ids)
        save_summary(s_rag, settings.data_dir, "naive_rag")
        summaries.append(s_rag)

    t = Table(title=f"relate-rca eval - {tag} brain, {len(incident_ids)} incidents")
    t.add_column("predictor", style="bold")
    t.add_column("n", justify="right")
    t.add_column("service acc", justify="right")
    t.add_column("change acc", justify="right")
    t.add_column("mean steps", justify="right")
    for s in summaries:
        t.add_row(s.predictor, str(s.n), f"{s.service_accuracy:.0%}", f"{s.change_accuracy:.0%}",
                  f"{s.mean_steps:.1f}")
    console.print(t)
    warm_gain = (
        f"memory effect: cold {s_cold.service_accuracy:.0%} -> warm {s_warm.service_accuracy:.0%}"
        f" (change acc {s_cold.change_accuracy:.0%} -> {s_warm.change_accuracy:.0%})"
    )
    console.print(f"[magenta]{warm_gain}[/]")
    db.close()


if __name__ == "__main__":
    main()
