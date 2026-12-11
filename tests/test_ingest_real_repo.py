"""Judge-flow tests: any real repo -> standalone .rl -> open and query it.

Covers scripts/ingest_real_repo.py (the "build a .rl from any repo" CLI),
scripts/query_store.py (the read-only inspector), the commit-message -> service
mapping, the compose long-form depends_on fix, and the STORE_PATH override.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from rca_agent.config import Settings
from rca_agent.importers import import_compose, import_github_commits, import_otel_traces
from rca_agent.store.graph import RelateGraph

ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


@pytest.fixture()
def scratch_repo(tmp_path):
    """A tiny but real git repository (2 commits)."""
    repo = tmp_path / "scratch-repo"
    repo.mkdir()
    _git("init", "-q", cwd=repo)
    _git("-c", "user.name=judge", "-c", "user.email=judge@example.com",
         "commit", "-q", "--allow-empty", "-m", "chore(config): tune pool size", cwd=repo)
    _git("-c", "user.name=judge", "-c", "user.email=judge@example.com",
         "commit", "-q", "--allow-empty", "-m", "fix: second commit", cwd=repo)
    return repo


def test_cli_builds_store_from_scratch_repo(scratch_repo, tmp_path):
    """End-to-end: the documented one-liner produces a queryable .rl store."""
    out = tmp_path / "judge.rl"
    res = subprocess.run(
        [sys.executable, "scripts/ingest_real_repo.py", "--repo", str(scratch_repo),
         "--service", "scratch", "--out", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert res.returncode == 0, res.stderr
    db = RelateGraph(out)
    counts = db.counts()
    assert counts["deploys"] == 2
    assert counts["services"] >= 1
    db.close()


def test_cli_auto_detects_compose(scratch_repo, tmp_path):
    (scratch_repo / "compose.yaml").write_text(
        "services:\n  web:\n    depends_on:\n      - api\n  api:\n",
        encoding="utf-8",
    )
    out = tmp_path / "judge.rl"
    res = subprocess.run(
        [sys.executable, "scripts/ingest_real_repo.py", "--repo", str(scratch_repo),
         "--out", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert res.returncode == 0, res.stderr
    db = RelateGraph(out)
    assert db.counts()["calls"] == 1  # web -> api
    db.close()


def test_cli_survives_non_git_repo(tmp_path):
    """A non-git directory warns and still produces a valid (empty) store."""
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    out = tmp_path / "empty.rl"
    res = subprocess.run(
        [sys.executable, "scripts/ingest_real_repo.py", "--repo", str(plain), "--out", str(out)],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert res.returncode == 0, res.stderr
    assert "not a git repository" in (res.stderr + res.stdout)
    db = RelateGraph(out)
    assert db.counts()["deploys"] == 0
    db.close()


def test_commit_message_maps_to_real_service(tmp_path):
    """Renovate-style commits land on the matching service; unknown scopes do not."""
    db = RelateGraph(tmp_path / "map.rl")
    import_compose(db, "services:\n  payment:\n  frontend:\n  repo:\n")
    res = import_github_commits(db, {
        "service": "repo",
        "commits": [
            {"id": "aaaaaaaa", "message": "fix(deps): update src-payment (#4492)"},
            {"id": "bbbbbbbb", "message": "fix(frontend): show cart quantities above 10 (#4523)"},
            {"id": "cccccccc", "message": "chore(deps): lock file maintenance (#4497)"},
            {"id": "dddddddd", "message": "chore(deps): update src-nonexistent (#1)"},
        ],
    })
    by_change = {d["change_id"]: d["service"] for d in res["deploys_imported"]}
    assert by_change["GH-aaaaaaaa"] == "payment"       # src-<name> token
    assert by_change["GH-bbbbbbbb"] == "frontend"      # conventional scope
    assert by_change["GH-cccccccc"] == "repo"          # scope 'deps' -> no phantom service
    assert by_change["GH-dddddddd"] == "repo"          # service not in graph -> default
    db.close()


def test_compose_long_form_depends_on(tmp_path):
    """`kafka: {}` style entries must not be silently dropped."""
    db = RelateGraph(tmp_path / "compose.rl")
    res = import_compose(db, (
        "services:\n"
        "  frontend:\n"
        "    depends_on:\n"
        "      image-provider:\n"
        "        condition: service_healthy\n"
        "      kafka: {}\n"
    ))
    edges = {(e["from"], e["to"]) for e in res["edges_upserted"]}
    assert ("frontend", "kafka") in edges
    assert ("frontend", "image-provider") in edges
    db.close()


def test_otel_incident_honors_onset_ts(tmp_path):
    db = RelateGraph(tmp_path / "otel.rl")
    payload = {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "a"}}]},
                "scopeSpans": [{"spans": [{"spanId": "s1", "name": "op",
                                           "status": {"code": 2, "message": "boom"}}]}],
            }
        ]
    }
    res = import_otel_traces(db, payload, onset_ts="2026-12-09T08:59:13Z")
    assert res["incident_id"]
    incident = db.get_incident(res["incident_id"])
    assert incident["onset_ts"] == "2026-12-09T08:59:13Z"
    db.close()


def test_query_store_cli_one_shot(tmp_path):
    """The judge inspector runs a one-shot Cypher query on a built store."""
    out = tmp_path / "inspect.rl"
    db = RelateGraph(out)
    import_compose(db, "services:\n  web:\n    depends_on:\n      - api\n  api:\n")
    import_github_commits(db, {"service": "repo", "commits": [
        {"id": "aaaaaaaa", "timestamp": "2026-12-11T00:00:00Z", "message": "feat: initial"}]})
    db.close()
    res = subprocess.run(
        [sys.executable, "scripts/query_store.py", "--database", str(out),
         "--cypher", "MATCH (d:Deploy)-[:SHIPPED]->(s:Service) RETURN d.change_id AS change, s.name AS service"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert res.returncode == 0, res.stderr
    assert "GH-aaaaaaaa" in res.stdout and "repo" in res.stdout


def test_query_store_reports_missing_store(tmp_path):
    res = subprocess.run(
        [sys.executable, "scripts/query_store.py", "--database", str(tmp_path / "nope.rl")],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert res.returncode != 0
    assert "store not found" in res.stderr


def test_store_path_override(monkeypatch, tmp_path):
    """STORE_PATH redirects console/eval/scripts to any other .rl file."""
    monkeypatch.setenv("STORE_PATH", "data/real_repo.rl")
    s = Settings()
    assert s.store_path == ROOT / "data" / "real_repo.rl"
    monkeypatch.setenv("STORE_PATH", str(tmp_path / "elsewhere.rl"))
    s2 = Settings()
    assert s2.store_path == tmp_path / "elsewhere.rl"
    monkeypatch.delenv("STORE_PATH")
    s3 = Settings()
    assert s3.store_path == ROOT / "data" / "incident_world.rl"
