#!/usr/bin/env python3
"""Ingest a real repo's git history, Docker Compose topology, and optional OTel traces into a .rl store."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rca_agent.importers import import_compose, import_github_commits, import_otel_traces
from rca_agent.store.graph import RelateGraph


def read_git_commits(repo: Path, limit: int = 25) -> list[dict]:
    fmt = "%H%x1f%aI%x1f%an%x1f%s"
    out = subprocess.check_output(
        ["git", "-C", str(repo), "log", f"-n{limit}", f"--pretty=format:{fmt}"],
        text=True,
    )
    commits = []
    for line in out.splitlines():
        if not line.strip():
            continue
        sha, ts, author, msg = line.split("\x1f", 3)
        commits.append({"id": sha, "timestamp": ts, "author": author, "message": msg})
    return commits


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--repo", default=".", help="Path to target git repository")
    p.add_argument("--service", default="relate-rca", help="Default service name for commits")
    p.add_argument("--compose", default="", help="Optional path to docker-compose.yml")
    p.add_argument("--otel", default="", help="Optional path to OTLP JSON trace")
    p.add_argument("--out", default="data/real_repo.rl", help="Output .rl store path")
    args = p.parse_args()

    repo = Path(args.repo).resolve()
    db = RelateGraph(args.out)

    if args.compose:
        compose_res = import_compose(db, Path(args.compose).read_text(encoding="utf-8"))
        print("Compose imported:", compose_res)

    commits = read_git_commits(repo)
    if commits:
        gh_res = import_github_commits(db, {"service": args.service, "commits": commits})
        print("Git commits imported:", gh_res)

    if args.otel:
        otel_payload = json.loads(Path(args.otel).read_text(encoding="utf-8"))
        otel_res = import_otel_traces(db, otel_payload, create_incident_on_error=True)
        print("OTel traces imported:", otel_res)

    print(f"Done. Inspect with: relate --database {args.out} --read-only")


if __name__ == "__main__":
    main()
