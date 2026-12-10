#!/usr/bin/env python3
"""Generate the synthetic ShopMart world and load it into ONE embedded Relate store.

Output: data/incident_world.rl - the whole world (topology, 90 days of deploys,
incidents with ground truth, alerts, log lines) in a single file that ships
in the repo. Judges can open it; you can rebuild it deterministically.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse

from rca_agent.config import settings
from rca_agent.store.graph import RelateGraph
from rca_agent.world.generator import generate_world


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the one-file incident world")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--incidents", type=int, default=30)
    parser.add_argument("--store", default=str(settings.store_path))
    parser.add_argument("--force", action="store_true", help="regenerate even if the store exists")
    args = parser.parse_args()

    store_path = Path(args.store)
    if store_path.exists() and not args.force:
        db = RelateGraph(store_path)
        print(f"Store already exists: {store_path}")
        print(f"  counts: {db.counts()}")
        print("  (use --force to regenerate deterministically)")
        db.close()
        return
    if store_path.exists() and args.force:
        # Relate persists by appending; delete so the rebuilt file is compact.
        store_path.unlink()

    print(f"Generating world (seed={args.seed}, incidents={args.incidents}) ...")
    generate_world(seed=args.seed, n_incidents=args.incidents, data_dir=settings.data_dir, quiet=True)
    world = json.loads((settings.data_dir / "world.json").read_text(encoding="utf-8"))
    ops = json.loads((settings.data_dir / "ops.json").read_text(encoding="utf-8"))

    db = RelateGraph(store_path)
    counts = db.load_world(world, ops)
    db.close()
    print(f"Wrote {store_path} ({store_path.stat().st_size / 1024:.0f} KB)")
    print(f"  counts: {counts}")
    print("\nInspect it (no server needed):")
    print(f'  python -c "import relate; db=relate.connect(\'{store_path}\'); '
          f"print(list(db.execute('MATCH (i:Incident)-[:ROOT_CAUSE]->(s) RETURN i.incident_id, s.name')))\"")


if __name__ == "__main__":
    main()
