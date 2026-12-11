"""Tests for the unified relate-rca CLI (rca_agent/cli.py).

The CLI must give judges the same verification the README promises:
build any store, inspect any store, query any store, solve one incident,
and never silently overwrite the committed judge store.
"""

import os

from pathlib import Path

import pytest

from rca_agent import cli
from rca_agent.config import settings

ROOT = Path(__file__).resolve().parents[1]

ALL_COMMANDS = ["build", "ingest", "inspect", "query", "solve", "demo", "eval", "mirror", "mcp", "serve"]


@pytest.fixture(scope="module")
def cli_store(tmp_path_factory):
    """One small synthetic world built through the CLI itself.

    Redirects settings.data_dir so world.json/ops.json land in tmp,
    not over the committed seed-42 files in data/.
    """
    d = tmp_path_factory.mktemp("cli")
    store = d / "cli_world.rl"
    old_data_dir = settings.data_dir
    settings.data_dir = d
    try:
        cli.main(["build", "--store", str(store), "--seed", "7", "--incidents", "6", "--force"])
    finally:
        settings.data_dir = old_data_dir
    return store


def test_cli_help_lists_all_commands(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for command in ALL_COMMANDS:
        assert command in out, f"missing subcommand: {command}"


def test_cli_build_creates_queryable_store(cli_store):
    assert cli_store.exists() and cli_store.stat().st_size > 0


def test_cli_inspect_overview(cli_store, capsys):
    cli.main(["inspect", "--store", str(cli_store)])
    out = capsys.readouterr().out
    assert "Service" in out  # node counts table


def test_cli_query_incident_count(cli_store, capsys):
    cli.main(["query", "--store", str(cli_store),
              "--cypher", "MATCH (i:Incident) RETURN count(i) AS n"])
    out = capsys.readouterr().out
    assert "6" in out  # 6 incidents generated


def test_cli_solve_single_incident(cli_store, capsys):
    cli.main(["solve", "INC-0001", "--store", str(cli_store), "--no-write"])
    out = capsys.readouterr().out
    assert "root cause" in out.lower()
    assert "evidence trail" in out.lower()


def test_cli_solve_rejects_unknown_incident(cli_store, capsys):
    with pytest.raises(SystemExit):
        cli.main(["solve", "INC-9999", "--store", str(cli_store)])
    out = capsys.readouterr().out
    assert "No incident INC-9999" in out


def test_cli_ingest_guard_protects_judge_store():
    """--repo . --store data/real_repo.rl must be refused (the old overwrite hazard)."""
    with pytest.raises(SystemExit) as exc:
        cli.main(["ingest", "--repo", ".", "--store", "data/real_repo.rl"])
    assert "[guard]" in str(exc.value)


def test_cli_honours_store_flag_for_solve(cli_store, capsys, monkeypatch):
    """--store must reach the RelateGraph constructor as an absolute path."""
    seen = {}

    real_init = __import__("rca_agent.store.graph", fromlist=["RelateGraph"]).RelateGraph.__init__

    def spy_init(self, path, *a, **kw):
        seen["path"] = Path(str(path))
        return real_init(self, path, *a, **kw)

    monkeypatch.setattr("rca_agent.store.graph.RelateGraph.__init__", spy_init)
    cli.main(["solve", "INC-0002", "--store", str(cli_store), "--no-write"])
    assert seen["path"].resolve() == cli_store.resolve()
    assert "root cause" in capsys.readouterr().out.lower()


def test_cli_mcp_delegates_to_server(cli_store, monkeypatch):
    """`relate-rca mcp` must honour --store and hand the process to the stdio server."""
    import rca_agent.mcp_server as mcp_server

    called = {}
    monkeypatch.setattr(mcp_server, "main", lambda: called.setdefault("ran", True))
    cli.main(["mcp", "--store", str(cli_store)])
    assert called.get("ran"), "mcp_server.main() was not invoked"
    assert Path(os.environ["STORE_PATH"]).resolve() == cli_store.resolve()
