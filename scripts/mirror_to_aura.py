#!/usr/bin/env python3
"""Optional: mirror the SAME world into a real Neo4j server (AuraDB Free).

Why this exists: every statement in rca_agent/store/graph.py is standard
Cypher. This script proves it - it loads the identical world into Neo4j by
wrapping the neo4j driver in a 40-line adapter that mimics the relate API.
Same queries, production engine, zero code changes to the store.

Usage:
    pip install neo4j
    AURA_URI=neo4j+s://xxxx.databases.neo4j.io AURA_PASSWORD=... \
        python scripts/mirror_to_aura.py
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import os

from rca_agent.config import settings


class _Cursor:
    """Mimics the subset of the relate cursor the store uses."""

    def __init__(self, result):
        self._records = list(result)
        result.consume()

    def fetchone(self):
        return self._records[0] if self._records else None

    def __iter__(self):
        return iter(self._records)


class _Neo4jAsRelate:
    """A neo4j driver session dressed up as a relate connection."""

    def __init__(self, uri: str, user: str, password: str):
        from neo4j import GraphDatabase

        self._driver = GraphDatabase.driver(uri, auth=(user, password))
        self._session = self._driver.session()

    def execute(self, cypher: str, params: dict | None = None):
        return _Cursor(self._session.run(cypher, parameters=params or {}))

    def closed(self) -> bool:  # attribute-style parity with relate
        return False

    @property
    def autocommit(self) -> bool:
        return True

    def close(self) -> None:
        self._session.close()
        self._driver.close()


def main() -> None:
    uri = os.getenv("AURA_URI") or os.getenv("NEO4J_URI")
    password = os.getenv("AURA_PASSWORD") or os.getenv("NEO4J_PASSWORD")
    user = os.getenv("AURA_USERNAME") or os.getenv("NEO4J_USERNAME", "neo4j")
    if not uri or not password:
        print("Set AURA_URI and AURA_PASSWORD (see .env.example). Get a free instance at neo4j.com/aura.")
        sys.exit(1)

    from rca_agent.store.graph import RelateGraph
    from rca_agent.world.generator import generate_world

    world_file = settings.data_dir / "world.json"
    ops_file = settings.data_dir / "ops.json"
    if not (world_file.exists() and ops_file.exists()):
        print("world JSONs not found - regenerating deterministically (seed 42) ...")
        generate_world(seed=42, n_incidents=30, data_dir=settings.data_dir, quiet=True)
    world = json.loads(world_file.read_text(encoding="utf-8"))
    ops = json.loads(ops_file.read_text(encoding="utf-8"))

    source = RelateGraph(settings.store_path)
    counts_local = source.counts()
    source.close()

    neo = _Neo4jAsRelate(uri, user, password)
    # Reuse the store's exact loading code against the real server.
    graph = RelateGraph.__new__(RelateGraph)
    graph._db = neo
    graph.db_path = "neo4j:" + uri
    counts = graph.load_world(world, ops)
    neo.close()

    print(f"Mirrored to {uri}")
    print(f"  local Relate: {counts_local}")
    print(f"  Neo4j server: {counts}")


if __name__ == "__main__":
    main()
