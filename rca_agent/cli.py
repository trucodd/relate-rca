#!/usr/bin/env python3
"""relate-rca CLI - one command for the whole project, wired to the same core as the UI.

The .rl file IS the database, so everything here works with zero servers:

    relate-rca build     generate the synthetic incident world into a .rl store
    relate-rca ingest    build a .rl store from ANY real repo (git + compose + OTel)
    relate-rca inspect   read-only overview of any .rl store (counts + canned queries)
    relate-rca query     run one read-only Cypher query against any .rl store
    relate-rca solve     run the RCA agent on ONE incident, print verdict + evidence
    relate-rca demo      the 2-minute demo arc (CHAOS -> VILLAIN -> HERO -> RECEIPT)
    relate-rca eval      score graph agent vs naive RAG on incidents with ground truth
    relate-rca mirror    load the same world into a Neo4j Aura server
    relate-rca mcp       expose the RCA agent as MCP tools for Claude Code / Cursor (stdio)
    relate-rca serve     start the live console UI against the same store

Every subcommand takes --store (or honours STORE_PATH). The UI (serve) and this
CLI are two surfaces over the same core (rca_agent + the same .rl file):
the CLI covers the data lifecycle and automation, the UI covers interactive
investigation. Neither duplicates the other.

The heavier commands delegate to scripts/ so there is exactly ONE
implementation of each workflow (scripts remain canonical):

    relate-rca build   -> scripts/build_world.py
    relate-rca ingest  -> scripts/ingest_real_repo.py
    relate-rca inspect -> scripts/query_store.py   (overview)
    relate-rca query   -> scripts/query_store.py   (one-shot Cypher)
    relate-rca demo    -> scripts/demo.py
    relate-rca eval    -> scripts/run_eval.py
    relate-rca mirror  -> scripts/mirror_to_aura.py
    relate-rca mcp     -> rca_agent/mcp_server.py (in-package: works even from wheel installs)
    relate-rca serve   -> server/main.py
    relate-rca solve   -> implemented here (the single-incident judge command)
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

VERSION = "0.5.1"

DEFAULT_STORE = "data/incident_world.rl"


def _resolve_store(raw: str | None) -> str | None:
    """Resolve a --store value to an absolute path (relative to the caller's cwd)."""
    if not raw:
        return None
    return str(Path(raw).expanduser().resolve())


def _set_store_env(store: str) -> None:
    """Make the requested store visible to rca_agent.config.settings (STORE_PATH)."""
    os.environ["STORE_PATH"] = store


def _run_script(script_name: str, argv: list[str]) -> None:
    """Delegate to a script's main() with patched argv (single implementation rule)."""
    path = ROOT / "scripts" / f"{script_name}.py"
    if not path.exists():  # wheel installs may not ship scripts/ - say so clearly
        sys.exit(
            f"[error] {path} not found - 'relate-rca {script_name}' needs the source checkout.\n"
            "Clone the repo and `pip install -e .` (see README), or run the script directly."
        )
    spec = importlib.util.spec_from_file_location(f"relate_rca_scripts.{script_name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.argv = [f"relate-rca ({script_name})"] + argv
    spec.loader.exec_module(module)  # module-level imports + sys.path setup
    module.main()


# --------------------------------------------------------------------------- #
# solve - the single-incident judge command (implemented directly on the core)
# --------------------------------------------------------------------------- #

def cmd_solve(args: argparse.Namespace) -> None:
    store = _resolve_store(args.store)
    if store:
        _set_store_env(store)

    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table

    from rca_agent.agent.graph import make_rca_agent
    from rca_agent.config import settings
    from rca_agent.llm import make_chat_model
    from rca_agent.store.graph import RelateGraph

    console = Console()
    db = RelateGraph(settings.store_path)
    counts = db.counts()

    incident_ids = [i["incident_id"] for i in db.list_incidents()]
    if args.incident_id not in incident_ids:
        console.print(f"[red]No incident {args.incident_id} in {db.db_path}[/]")
        shown = incident_ids[:12]
        if shown:
            console.print(f"Available ({len(incident_ids)} total): {', '.join(shown)}"
                          + (" ..." if len(incident_ids) > len(shown) else ""))
        if counts["incidents"] == 0:
            console.print("[dim]This store has no incidents at all - "
                          "re-ingest with --otel to create one from error spans.[/]")
        sys.exit(1)

    chat_model = make_chat_model(settings)
    agent = make_rca_agent(chat_model, db, write_memory=not args.no_write)
    console.print(Panel.fit(
        f"[bold]{db.db_path}[/]\n"
        f"{counts['services']} services | {counts['deploys']} deploys | "
        f"{counts['incidents']} incidents | [bold]{counts['cases']} cases in memory[/]",
        title=f"relate-rca solve {args.incident_id}",
        border_style="cyan",
    ))

    state = agent.run(args.incident_id)
    r = state["result"]

    console.rule("[bold green]verdict")
    console.print(f"  root cause : [bold]{r['root_cause_service']}[/]")
    console.print(f"  change     : {r['change_id'] or 'N/A'} ({r.get('change_type') or 'unknown'})")
    console.print(f"  confidence : {r.get('confidence', 0):.2f}   mode: {r.get('mode')}")
    console.print(f"  path       : {' -> '.join(r.get('evidence_path', [])) or '(direct)'}")
    for line in (r.get("key_log_lines") or [])[:3]:
        console.print(f"  log        : {line[:100]}")
    console.print(f"  reasoning  : {r.get('reasoning', '')[:300]}")

    console.rule("[bold magenta]evidence trail (written back to the same .rl)")
    for step in state.get("trace", []):
        console.print(f"  [bold cyan]{step['node']:>9}[/] | {step['message']}")

    console.rule("[bold blue]ground truth (if this store has it)")
    try:
        gt = db.get_incident(args.incident_id)["ground_truth"]
        truth_service = gt.get("root_cause_service")
        if truth_service:
            match = truth_service == r["root_cause_service"]
            change_match = (gt.get("change_id") or r.get("change_id")) and \
                gt.get("change_id") == r.get("change_id")
            console.print(
                f"  truth: {truth_service} ({gt.get('change_id') or 'N/A'}) -> "
                f"[bold {'green' if match else 'red'}]{'CORRECT' if match else 'WRONG'}[/]"
                f" | change-id match: {'yes' if change_match else 'no'}"
            )
        else:
            console.print("  (no baked ground truth - this incident was ingested from real telemetry;\n"
                          "   verify the evidence trail above: deploys in the window, error logs, call path)")
    except Exception:
        console.print("  (no ground truth recorded in this store - verify manually)")

    console.print(f"\n[dim]Query the evidence yourself:[/] relate-rca query --store {settings.store_path} "
                  "--cypher \"MATCH (r:Run)-[:BLAMED]->(s:Service) RETURN r.incident_id, s.name\"")
    db.close()


# --------------------------------------------------------------------------- #
# delegation wrappers (one implementation lives in each script)
# --------------------------------------------------------------------------- #

def cmd_build(args: argparse.Namespace) -> None:
    argv = ["--store", _resolve_store(args.store) or DEFAULT_STORE,
            "--seed", str(args.seed), "--incidents", str(args.incidents)]
    if args.force:
        argv.append("--force")
    _run_script("build_world", argv)


def cmd_ingest(args: argparse.Namespace) -> None:
    argv = ["--repo", args.repo, "--service", args.service,
            "--out", _resolve_store(args.store)]
    if args.compose:
        argv += ["--compose", *args.compose]
    if args.otel:
        argv += ["--otel", args.otel]
    if args.incident_ts:
        argv += ["--incident-ts", args.incident_ts]
    argv += ["--limit", str(args.limit)]
    if args.fresh:
        argv.append("--fresh")
    _run_script("ingest_real_repo", argv)


def cmd_inspect(args: argparse.Namespace) -> None:
    argv = ["--store", _resolve_store(args.store)]
    for label in args.label:
        argv += ["--label", label]
    _run_script("query_store", argv)


def cmd_query(args: argparse.Namespace) -> None:
    argv = ["--store", _resolve_store(args.store), "--cypher", args.cypher]
    _run_script("query_store", argv)


def cmd_demo(args: argparse.Namespace) -> None:
    argv = ["--mode", args.mode]
    store = _resolve_store(args.store)
    if store:
        argv += ["--store", store]
    _run_script("demo", argv)


def cmd_eval(args: argparse.Namespace) -> None:
    argv = []
    store = _resolve_store(args.store)
    if store:
        argv += ["--store", store]
    if args.limit:
        argv += ["--limit", str(args.limit)]
    if args.skip_baseline:
        argv.append("--skip-baseline")
    _run_script("run_eval", argv)


def cmd_mirror(args: argparse.Namespace) -> None:
    _run_script("mirror_to_aura", [])


def cmd_serve(args: argparse.Namespace) -> None:
    store = _resolve_store(args.store)
    if store:
        _set_store_env(store)
    if args.port:
        os.environ["PORT"] = str(args.port)
    server_main = ROOT / "server" / "main.py"
    if not server_main.exists():
        sys.exit("[error] server/ not found - 'relate-rca serve' needs the source checkout.")
    spec = importlib.util.spec_from_file_location("relate_rca_server", server_main)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main()


def cmd_mcp(args: argparse.Namespace) -> None:
    """Hand the process to the stdio MCP server against the requested store.

    Same pattern as `serve`: set STORE_PATH, then run the in-package server
    (rca_agent/mcp_server.py) in-process. Speaks JSON-RPC 2.0 over stdin/stdout,
    so editors (Claude Code, Cursor, ...) launch it as `relate-rca mcp`.
    """
    store = _resolve_store(args.store)
    if store:
        _set_store_env(store)
    from rca_agent.mcp_server import main as mcp_main

    mcp_main()


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="relate-rca",
        description="RCA agent on an embedded Relate (.rl) graph store by Neo4j - "
                    "one command for build/ingest/inspect/query/solve/demo/eval/mirror/mcp/serve.",
    )
    p.add_argument("--version", action="version", version=f"relate-rca {VERSION}")

    sub = p.add_subparsers(dest="command", required=True, metavar="<command>")

    sp = sub.add_parser("build", help="generate the synthetic incident world into a .rl store")
    sp.add_argument("--store", default=DEFAULT_STORE, help="output .rl path (default: %(default)s)")
    sp.add_argument("--seed", type=int, default=42)
    sp.add_argument("--incidents", type=int, default=30)
    sp.add_argument("--force", action="store_true", help="regenerate even if the store exists")
    sp.set_defaults(func=cmd_build)

    sp = sub.add_parser("ingest", help="build a .rl store from any real repo (git + compose + OTel)")
    sp.add_argument("--repo", default=".", help="path to the target git repository (default: .)")
    sp.add_argument("--service", default="relate-rca",
                    help="default service name for unmapped commits (default: %(default)s)")
    sp.add_argument("--store", default="data/my_repo.rl", help="output .rl path (default: %(default)s)")
    sp.add_argument("--compose", default="auto", nargs="+",
                    help="compose file(s) to import; 'auto' detects them (default: auto)")
    sp.add_argument("--otel", default="", help="optional OTLP JSON trace to import")
    sp.add_argument("--incident-ts", default="", help="onset timestamp for the OTel incident")
    sp.add_argument("--limit", type=int, default=25, help="max git commits (default 25)")
    sp.add_argument("--fresh", action="store_true", help="recreate the output store from scratch")
    sp.set_defaults(func=cmd_ingest)

    sp = sub.add_parser("inspect", help="read-only overview of a .rl store (counts + canned queries)")
    sp.add_argument("--store", default="data/real_repo.rl", help=".rl path (default: %(default)s)")
    sp.add_argument("--label", action="append", default=[], help="extra node label to count (repeatable)")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("query", help="run one read-only Cypher query against a .rl store")
    sp.add_argument("--store", default="data/real_repo.rl", help=".rl path (default: %(default)s)")
    sp.add_argument("--cypher", required=True, help='e.g. "MATCH (s:Service) RETURN s.name LIMIT 10"')
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("solve", help="run the RCA agent on ONE incident and print verdict + evidence")
    sp.add_argument("incident_id", help="e.g. INC-0001 (synthetic) or OTEL-0001 (real repo)")
    sp.add_argument("--store", default=None, help=".rl path (default: STORE_PATH or data/incident_world.rl)")
    sp.add_argument("--no-write", action="store_true", help="memory-cold run: do not write a Case node")
    sp.set_defaults(func=cmd_solve)

    sp = sub.add_parser("demo", help="the 2-minute demo arc (CHAOS -> VILLAIN -> WARM-UP -> HERO -> RECEIPT)")
    sp.add_argument("--store", default=None, help=".rl path with ground-truth incidents (default: STORE_PATH)")
    sp.add_argument("--mode", choices=["auto", "heuristic", "llm"], default="auto")
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("eval", help="score graph agent (cold/warm memory) vs naive RAG")
    sp.add_argument("--store", default=None, help=".rl path with ground-truth incidents (default: STORE_PATH)")
    sp.add_argument("--limit", type=int, default=0, help="evaluate only the first N incidents")
    sp.add_argument("--skip-baseline", action="store_true")
    sp.set_defaults(func=cmd_eval)

    sp = sub.add_parser("mirror", help="load the same world into a Neo4j Aura server (AURA_URI/AURA_PASSWORD)")
    sp.set_defaults(func=cmd_mirror)

    sp = sub.add_parser("mcp", help="expose diagnose/Cypher tools to Claude Code, Cursor, etc. (stdio MCP)")
    sp.add_argument("--store", default=None, help=".rl path (default: STORE_PATH or data/incident_world.rl)")
    sp.set_defaults(func=cmd_mcp)

    sp = sub.add_parser("serve", help="start the live console UI against the same store")
    sp.add_argument("--store", default=None, help=".rl path (default: STORE_PATH or data/incident_world.rl)")
    sp.add_argument("--port", type=int, default=None, help="port (default: PORT env or 3000)")
    sp.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
