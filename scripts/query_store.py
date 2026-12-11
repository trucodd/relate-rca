#!/usr/bin/env python3
"""Open and query any Relate .rl store - the judge-facing CLI inspector.

Relate (by Neo4j) is embedded: a .rl file IS the database. There is no
server to start, and the relate-db pip package ships no CLI of its own -
so this script is the project's one-command window into any store.

Usage:
    # instant overview: node counts + canned queries
    python scripts/query_store.py --store data/real_repo.rl

    # one-shot Cypher, read-only (any query you like)
    python scripts/query_store.py --store data/real_repo.rl \
        --cypher "MATCH (d:Deploy)-[:SHIPPED]->(s:Service) RETURN d.ts, d.change_id, s.name ORDER BY d.ts DESC LIMIT 5"

(--database is accepted as a legacy alias of --store.)

The store is opened read-only: no writes, no locks taken, safe for inspection.
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from rich.console import Console
    from rich.table import Table
except ImportError:  # rich is in requirements.txt; fall back to plain prints
    Console = None

LABELS = ["Service", "Team", "Deploy", "Incident", "Alert", "LogLine", "Case", "Run", "TraceStep"]

CANNED = [
    ("services with the most upstream dependents (blast radius)",
     "MATCH (a:Service)-[:CALLS]->(s:Service) "
     "WITH s, count(a) AS dependents RETURN s.name AS service, dependents ORDER BY dependents DESC LIMIT 5"),
    ("latest deploys (real git history)",
     "MATCH (d:Deploy)-[:SHIPPED]->(s:Service) "
     "RETURN d.ts AS ts, d.change_id AS change_id, s.name AS service, d.change_type AS type "
     "ORDER BY d.ts DESC LIMIT 5"),
    ("incidents",
     "MATCH (i:Incident) RETURN i.incident_id AS id, i.title AS title, i.severity AS severity"),
    ("recorded agent runs (verdicts + confidence)",
     "MATCH (r:Run) RETURN r.incident_id AS incident, r.verdict_service AS blamed, "
     "r.verdict_change_id AS change, r.confidence AS confidence"),
]


def _fmt(value) -> str:
    text = str(value)
    return text if len(text) <= 64 else text[:61] + "..."


def _print_records(records: list) -> None:
    if not records:
        print("  (no rows)")
        return
    keys = list(records[0].keys())
    if Console is not None:
        table = Table(*keys)
        for rec in records:
            table.add_row(*[_fmt(rec[k]) for k in keys])
        Console().print(table)
    else:
        width = max(len(k) for k in keys)
        for rec in records:
            print("  " + "  ".join(f"{k}: {_fmt(rec[k])}" for k in keys))
        _ = width


def run_query(db, cypher: str, title: str = "") -> None:
    if title:
        print(f"\n--- {title}")
    try:
        records = [rec.data() for rec in db.execute(cypher)]
    except Exception as exc:  # surface engine errors without a traceback wall
        print(f"  [error] query failed: {exc}", file=sys.stderr)
        sys.exit(1)
    _print_records(records)


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect a Relate .rl store (read-only)")
    parser.add_argument("--store", "--database", dest="database",
                        default="data/real_repo.rl", help="Path to the .rl store")
    parser.add_argument("--cypher", default="",
                        help="Run this one Cypher query instead of the canned overview")
    parser.add_argument("--label", action="append", default=[],
                        help="Additional node label to count in the overview (repeatable)")
    args = parser.parse_args()

    path = Path(args.database)
    if not path.exists():
        sys.exit(
            f"[error] store not found: {path}\n"
            "Build one first, e.g.: python scripts/ingest_real_repo.py --repo . --out data/my_repo.rl"
        )

    import relate

    try:
        db = relate.connect(str(path), read_only=True)
    except Exception as exc:
        sys.exit(f"[error] cannot open {path} read-only: {exc}\n"
                 "(a .rl bundle admits one process at a time - close the writer/server and retry)")

    if args.cypher:
        run_query(db, args.cypher)
        db.close()
        return

    print(f"Relate store: {path}  (read-only)\n")
    labels = LABELS + [lb for lb in args.label if lb not in LABELS]
    for label in labels:
        try:
            rec = db.execute(f"MATCH (n:{label}) RETURN count(n) AS n").fetchone()
        except Exception:
            continue  # label not used in this store
        if rec and rec["n"]:
            print(f"  {label:<10} {rec['n']:>6}")

    for title, cypher in CANNED:
        try:
            run_query(db, cypher, title)
        except SystemExit:
            print(f"  (skipped: {title} - query not supported on this store)")

    print("\nRun your own query:  python scripts/query_store.py --store "
          f"{path} --cypher \"MATCH (s:Service) RETURN s.name LIMIT 10\"")
    db.close()


if __name__ == "__main__":
    main()
