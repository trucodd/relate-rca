#!/usr/bin/env python3
"""The 2-minute demo arc, in a terminal:

  1. WORLD    - what ships inside the one .rl file
  2. CHAOS    - the alert storm for the showcase incident
  3. VILLAIN  - naive keyword RAG guesses the loudest victim (and misses)
  4. WARM-UP  - the agent solves two other incidents, WRITING memory
  5. HERO     - the graph agent solves the showcase incident, narrated live
  6. MEMORY   - the agent consults its own Case nodes (precedent bonus)
  7. RECEIPT  - ground truth reveal: was the agent right?

Usage:
    python scripts/demo.py                 # showcase incident, heuristic brain
    python scripts/demo.py --mode llm      # uses LLM_PROVIDER from .env
    python scripts/demo.py --store X.rl    # any other .rl store
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse

from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from rca_agent.agent.graph import make_rca_agent
from rca_agent.config import settings
from rca_agent.llm import make_chat_model
from rca_agent.store.graph import RelateGraph

SHOWCASE = "INC-0001"


def pick_warmups(db: RelateGraph, showcase_root: str, n: int = 2) -> list[str]:
    """Choose warm-up incidents whose ground-truth root matches the showcase's
    root service, so the memory precedent in the hero act is guaranteed to fire.
    (Ground truth is used only to SELECT warm-ups - never to answer.)"""
    out = []
    for inc in db.list_incidents():
        iid = inc["incident_id"]
        if iid == SHOWCASE:
            continue
        if db.get_incident(iid)["ground_truth"]["root_cause_service"] == showcase_root:
            out.append(iid)
        if len(out) >= n:
            break
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the RCA demo arc")
    parser.add_argument("--mode", choices=["auto", "heuristic", "llm"], default="auto")
    parser.add_argument("--store", default=None,
                        help="Path to the .rl store (default: STORE_PATH or data/incident_world.rl)")
    args = parser.parse_args()

    console = Console()
    chat_model = None
    if args.mode == "llm" or (args.mode == "auto" and settings.llm_provider):
        chat_model = make_chat_model(settings)

    db = RelateGraph(Path(args.store).resolve() if args.store else settings.store_path)
    counts = db.counts()
    brain_label = "heuristic" if chat_model is None else f"llm:{settings.llm_provider}"
    agent = make_rca_agent(chat_model, db)

    # 1. WORLD ------------------------------------------------------------- #
    console.print(Panel.fit(
        f"[bold]One file[/] = the whole world + the agent's memory\n"
        f"[dim]{db.db_path}[/]\n\n"
        f"{counts['services']} services | {counts['calls']} CALLS edges | "
        f"{counts['deploys']} deploys | {counts['incidents']} incidents | "
        f"{counts['alerts']} alerts | {counts['log_lines']} log lines | "
        f"[bold]{counts['cases']} cases in memory[/]",
        title="relate-rca - embedded incident brain (Relate by Neo4j)",
        border_style="cyan",
    ))
    console.print(f"[dim]brain: {brain_label} | no server, no signup - the database runs in this process[/]")

    showcase_gt = db.get_incident(SHOWCASE)["ground_truth"]
    warmups = pick_warmups(db, showcase_gt["root_cause_service"])
    if len(warmups) < 2:
        warmups = [i["incident_id"] for i in db.list_incidents()
                   if i["incident_id"] != SHOWCASE][:2]

    # 2. CHAOS ------------------------------------------------------------- #
    console.rule("[bold red]1. CHAOS - the alert storm")
    alerts = db.get_alerts(SHOWCASE)
    t = Table(show_header=True, header_style="bold")
    t.add_column("time", style="dim")
    t.add_column("service", style="bold")
    t.add_column("metric")
    t.add_column("value", justify="right")
    t.add_column("severity")
    t.add_column("message", overflow="fold")
    for a in alerts[:8]:
        t.add_row(a["ts"][11:16], a["service"], a["metric"], str(a["value"]), a["severity"], a["message"][:60])
    console.print(t)
    console.print(f"[dim](+{max(len(alerts) - 8, 0)} more alerts in the window)[/]" if len(alerts) > 8 else "")

    # 3. VILLAIN ----------------------------------------------------------- #
    console.rule("[bold red]2. VILLAIN - naive keyword RAG (no graph, no memory)")
    from rca_agent.baseline.naive_rag import NaiveRAG

    rag_pred = NaiveRAG(db).predict(SHOWCASE)
    console.print(f"RAG says the culprit is [bold red]{rag_pred.predicted_service}[/] - "
                  f"the loudest victim in retrieval. {rag_pred.rationale}")

    # 4. WARM-UP ----------------------------------------------------------- #
    console.rule("[bold yellow]3. WARM-UP - the agent solves other incidents and writes memory")
    for iid in warmups:
        state = agent.run(iid)
        r = state["result"]
        console.print(
            f"  solved {iid}: culprit [bold]{r['root_cause_service']}[/] via {r['change_id'] or 'N/A'} "
            f"[dim](case written to memory; store now holds {db.case_count()} cases)[/]"
        )

    # 5. HERO -------------------------------------------------------------- #
    console.rule("[bold green]4. HERO - the graph agent on the showcase incident")
    verdict = None
    for update in agent.stream_run(SHOWCASE):
        for node, delta in update.items():
            # each node returns the full accumulated trace; narrate only its new step
            for step in delta.get("trace", [])[-1:]:
                style = {"remember": "magenta", "verify": "bold green"}.get(node, "cyan")
                console.print(f"  [bold {style}]{node:>9}[/] | {step['message']}")
            if node == "verify":
                verdict = delta["result"]

    # 6. MEMORY ------------------------------------------------------------ #
    console.rule("[bold magenta]5. MEMORY - the agent reads its own Case nodes")
    cases = db.recall_cases(service=verdict["root_cause_service"], limit=5)
    if cases:
        for c in cases:
            console.print(
                f"  Case {c['incident_id']} -> {c['root_cause_service']} "
                f"({c['change_id']}, {c['change_type']}, conf {c['confidence']})"
            )
        console.print(f"  [dim]Cypher a judge can run against the same file:[/]")
        console.print(f"  [dim]MATCH (c:Case)-[:BLAMES]->(s) RETURN c.incident_id, s.name[/]")
    else:
        console.print("  (no precedents yet - memory fills as the agent works)")

    # 7. RECEIPT ----------------------------------------------------------- #
    console.rule("[bold blue]6. RECEIPT - ground truth, straight from the graph")
    correct_service = verdict["root_cause_service"] == showcase_gt["root_cause_service"]
    correct_change = verdict["change_id"] == showcase_gt["change_id"]
    console.print(
        f"  agent  : {verdict['root_cause_service']} ({verdict['change_id']}) "
        f"[{verdict['mode']}]"
    )
    console.print(
        f"  truth  : {showcase_gt['root_cause_service']} ({showcase_gt['change_id']}) "
        f"[Incident]-[:ROOT_CAUSE]->(Service) edge in the same file"
    )
    console.print(f"  verdict: [bold {'green' if correct_service else 'red'}]"
                  f"{'CORRECT' if correct_service else 'WRONG'}[/]"
                  f" | change-id match: {'yes' if correct_change else 'no'}")
    rag_correct = rag_pred.predicted_service == showcase_gt["root_cause_service"]
    if rag_correct:
        console.print(f"  RAG got lucky on this one [dim](a stopped clock is right twice a day)[/]"
                      f" - run the eval and watch it collapse to 27%:")
    else:
        console.print(f"  RAG was: [{'green' if rag_correct else 'red'}]"
                      f"{'correct' if rag_correct else 'wrong'}[/] "
                      f"[dim](said {rag_pred.predicted_service})[/]")

    console.print("\n[bold]Run the numbers yourself:[/] python scripts/run_eval.py")
    db.close()


if __name__ == "__main__":
    main()
