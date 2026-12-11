#!/usr/bin/env python3
"""Ingest a real repo's git history, Compose topology, and optional OTel traces into a .rl store.

This is the "any real repo -> standalone .rl" builder:

    git commits                    -> (:Deploy)-[:SHIPPED]->(:Service)
                                      (Renovate-style commits like
                                      `fix(deps): update src-quote` are
                                      mapped to the matching service when
                                      the compose topology was imported)
    compose file in the repo root  -> (:Service)-[:CALLS]->(:Service)
                                      (auto-detected by default)
    OTLP JSON trace (--otel)       -> runtime call-graph edges + one
                                      (:Incident) when error spans exist

Examples:
    # snapshot the repo you are standing in
    python scripts/ingest_real_repo.py --repo . --service relate-rca --out data/my_repo.rl

    # rebuild the committed judge store from upstream opentelemetry-demo
    python scripts/ingest_real_repo.py --repo /tmp/otel-demo --service opentelemetry-demo \
        --compose /tmp/otel-demo/compose.yaml --otel data/real_repo_otlp_trace.json \
        --incident-ts 2026-12-09T08:59:13Z --out data/real_repo.rl --fresh

Inspect the result with: python scripts/query_store.py --database <out>
"""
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

COMPOSE_CANDIDATES = ["compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"]
JUDGE_STORE = ROOT / "data" / "real_repo.rl"   # committed artifact built from opentelemetry-demo


def read_git_commits(repo: Path, limit: int = 25) -> list[dict]:
    """Read the last `limit` commits; tolerate non-git dirs with a warning."""
    fmt = "%H%x1f%aI%x1f%an%x1f%s"
    try:
        out = subprocess.check_output(
            ["git", "-C", str(repo), "log", f"-n{limit}", f"--pretty=format:{fmt}"],
            text=True,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        print(
            f"[warn] {repo} is not a git repository (or git is unavailable) - skipping commit history",
            file=sys.stderr,
        )
        return []
    commits = []
    for line in out.splitlines():
        if not line.strip():
            continue
        sha, ts, author, msg = line.split("\x1f", 3)
        commits.append({"id": sha, "timestamp": ts, "author": author, "message": msg})
    return commits


def find_compose(repo: Path) -> Path | None:
    """Return the first compose file found in the repo root, if any."""
    for name in COMPOSE_CANDIDATES:
        candidate = repo / name
        if candidate.is_file():
            return candidate
    return None


def main() -> None:
    p = argparse.ArgumentParser(description="Build a standalone .rl store from any real repo")
    p.add_argument("--repo", default=".", help="Path to target git repository")
    p.add_argument("--service", default="relate-rca",
                   help="Default service name for commits that cannot be mapped to a component")
    p.add_argument("--compose", default="auto", nargs="+",
                   help="One or more compose files (merged in order, like `docker compose -f a -f b`); "
                        "'auto' (default) detects compose.yaml / docker-compose.yml in the repo root; "
                        "'' skips topology import")
    p.add_argument("--otel", default="", help="Optional path to OTLP JSON trace")
    p.add_argument("--incident-ts", default="",
                   help="Optional onset timestamp (ISO8601) for the OTel incident; default: now")
    p.add_argument("--limit", type=int, default=25, help="Max git commits to import (default 25)")
    p.add_argument("--out", default="data/my_repo.rl", help="Output .rl store path")
    p.add_argument("--fresh", action="store_true",
                   help="Recreate the output store from scratch (default: merge into an existing store)")
    args = p.parse_args()

    repo = Path(args.repo).resolve()
    out = Path(args.out)
    if not repo.exists():
        sys.exit(f"[error] repo not found: {repo}")
    if out.resolve() == JUDGE_STORE.resolve() and repo == ROOT:
        sys.exit(
            "[guard] refusing to write relate-rca's own history over the committed judge store.\n"
            "data/real_repo.rl ships built from open-telemetry/opentelemetry-demo. Ingest THIS repo into a\n"
            "different file instead, e.g.:  --repo . --out data/my_repo.rl\n"
            "(To legitimately rebuild the judge store, point --repo at an opentelemetry-demo checkout.)"
        )
    if args.fresh and out.exists():
        out.unlink()

    db = RelateGraph(out)

    # 1. topology ----------------------------------------------------------- #
    compose_paths: list[Path] = []
    if args.compose == "auto":
        found = find_compose(repo)
        if found:
            compose_paths = [found]
            print(f"[compose] auto-detected {found}")
        else:
            print("[compose] none found in repo root - skipping topology import")
    else:
        compose_paths = [Path(c) for c in args.compose]
    for compose_path in compose_paths:
        compose_res = import_compose(db, compose_path.read_text(encoding="utf-8"))
        print("Compose imported:",
              {"file": compose_path.name, "services": len(compose_res["services"]),
               "edges": len(compose_res["edges_upserted"])})

    # 2. git history -------------------------------------------------------- #
    commits = read_git_commits(repo, args.limit)
    if commits:
        gh_res = import_github_commits(db, {"service": args.service, "commits": commits})
        print("Git commits imported:",
              {"count": gh_res["count"],
               "services": sorted({d["service"] for d in gh_res["deploys_imported"]})})

    # 3. optional OTel traces ----------------------------------------------- #
    if args.otel:
        otel_payload = json.loads(Path(args.otel).read_text(encoding="utf-8"))
        otel_res = import_otel_traces(
            db, otel_payload, create_incident_on_error=True,
            onset_ts=args.incident_ts or None,
        )
        print("OTel traces imported:",
              {"services_seen": otel_res["services_seen"],
               "edges_upserted": len(otel_res["edges_upserted"]),
               "error_spans": otel_res["error_spans"],
               "incident_id": otel_res["incident_id"]})

    counts = db.counts()
    db.close()
    print(f"Done. Store: {out}")
    print(f"  {counts}")
    print(f"Inspect: python scripts/query_store.py --database {out}")


if __name__ == "__main__":
    main()
