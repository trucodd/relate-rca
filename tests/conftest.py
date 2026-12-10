import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json

import pytest

from rca_agent.store.graph import RelateGraph


@pytest.fixture(scope="session")
def world_dir(tmp_path_factory):
    """Build the synthetic world once per test session in a tmp dir."""
    from rca_agent.world.generator import generate_world

    d = tmp_path_factory.mktemp("world")
    generate_world(seed=7, n_incidents=8, data_dir=d, quiet=True)
    return d


@pytest.fixture(scope="session")
def db(world_dir):
    """One embedded Relate store holding the whole test world."""
    store = RelateGraph(world_dir / "test_world.rl")
    store.load_world(
        json.loads((world_dir / "world.json").read_text(encoding="utf-8")),
        json.loads((world_dir / "ops.json").read_text(encoding="utf-8")),
    )
    yield store
    store.close()


@pytest.fixture(scope="session")
def agent(db):
    from rca_agent.agent.graph import make_rca_agent

    return make_rca_agent(None, db)  # heuristic brain, deterministic
