#!/usr/bin/env python3
"""Render the hero service graph (neon style) from the one .rl world file.

Reads data/incident_world.rl with Relate, walks the real topology, and writes
a marketing-style graph image (default: docs/graph_hero.png):

  (:Service)-[:CALLS]->(:Service)   topology (purple nodes)
  paging alerts on the showcase incident (amber rings)
  the agent-cited propagation path (cyan hops + glowing arrows)
  the ROOT_CAUSE ground truth (red glow)

Usage:
    python scripts/render_graph.py                     # INC-0001, default out
    python scripts/render_graph.py --incident INC-0003 --out graph.png
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import networkx as nx
from matplotlib.patheffects import withStroke

from rca_agent.store.graph import RelateGraph
from rca_agent.config import settings

plt.rcParams["font.sans-serif"] = ["DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

BG, GRID = "#0a0e1a", "#1c2740"
NODE, CYAN, AMBER, RED, EDGE, TXT = "#8b5cf6", "#22d3ee", "#f59e0b", "#f85560", "#3a4668", "#dbe4f0"


def load_showcase(db: RelateGraph, incident_id: str) -> dict:
    rows = db._db.execute(
        "MATCH (s:Service) RETURN s.name AS name ORDER BY s.name")
    services = [dict(r)["name"] for r in rows]
    edges = [(dict(r)["src"], dict(r)["dst"]) for r in db._db.execute(
        "MATCH (a:Service)-[:CALLS]->(b:Service) RETURN a.name AS src, b.name AS dst")]
    alerts = sorted({dict(r)["service"] for r in db._db.execute(
        f"MATCH (i:Incident {{incident_id:'{incident_id}'}})-[:HAS_ALERT]->(a:Alert)-[:ON]->(s:Service) "
        "RETURN s.name AS service")})
    root_row = list(db._db.execute(
        f"MATCH (i:Incident {{incident_id:'{incident_id}'}})-[:ROOT_CAUSE]->(s:Service) RETURN s.name AS root"))
    root = dict(root_row[0])["root"]
    inc = dict(list(db._db.execute(
        f"MATCH (i:Incident {{incident_id:'{incident_id}'}}) "
        "RETURN i.root_change_id AS change_id, i.root_change_type AS change_type"))[0])
    return {"services": services, "edges": edges, "alerts": alerts,
            "root": root, "change": (inc.get("change_id"), inc.get("change_type"))}


def default_path(db: RelateGraph, incident_id: str, data: dict) -> list[str]:
    """Agent-cited-style walk: from the loudest paging service DOWN the CALLS
    edges to the ground-truth root. Override with --path if you want the exact
    path the agent cited in a given run."""
    G = nx.DiGraph()
    G.add_nodes_from(data["services"])
    G.add_edges_from(data["edges"])
    starts = [s for s in data["alerts"] if s in G]
    if not starts:
        return [data["root"]]
    start = starts[0]
    try:
        return nx.shortest_path(G, start, data["root"])
    except nx.NetworkXNoPath:
        return [start, data["root"]]


def render(data: dict, path_node: list[str], out: Path, caption_id: str) -> None:
    names, edges = data["services"], data["edges"]
    alerts, root = set(data["alerts"]), data["root"]

    fig = plt.figure(figsize=(19.2, 12.0), dpi=100)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1); ax.set_ylim(0, 1); ax.axis("off")
    fig.patch.set_facecolor(BG)

    for gx in [i / 21 for i in range(1, 21)]:
        ax.plot([gx, gx], [0, 1], color=GRID, lw=0.7, alpha=0.35, zorder=0)
        ax.plot([0, 1], [gx, gx], color=GRID, lw=0.7, alpha=0.35, zorder=0)

    G = nx.DiGraph()
    G.add_nodes_from(names)
    G.add_edges_from(edges)
    pos0 = nx.spring_layout(G, seed=11, k=2.2 / max(1, len(names)) ** 0.5, iterations=300)
    xs = [p[0] for p in pos0.values()]; ys = [p[1] for p in pos0.values()]
    X0, X1, Y0, Y1 = 0.055, 0.945, 0.105, 0.865
    pos = {n: (X0 + (p[0] - min(xs)) / (max(xs) - min(xs) + 1e-9) * (X1 - X0),
               Y0 + (p[1] - min(ys)) / (max(ys) - min(ys) + 1e-9) * (Y1 - Y0))
           for n, p in pos0.items()}
    if len(path_node) >= 3:
        pos[path_node[0]] = (0.235, 0.470)
        pos[path_node[1]] = (0.475, 0.520)
        pos[path_node[2]] = (0.700, 0.415)
    path_set = set(path_node)

    for _ in range(80):  # keep neighbors clear of the pinned path
        for a in [n for n in pos if n not in path_set]:
            fx = fy = 0.0
            for b in [n for n in pos if n not in path_set]:
                if a == b:
                    continue
                dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
                d2 = dx * dx + dy * dy + 1e-4
                if d2 < 0.012:
                    fx += dx / d2 * 0.00035; fy += dy / d2 * 0.00035
            for b in path_node:
                dx, dy = pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]
                d2 = dx * dx + dy * dy + 1e-4
                if d2 < 0.009:
                    fx += dx / d2 * 0.0008; fy += dy / d2 * 0.0008
            pos[a] = (min(X1, max(X0, pos[a][0] + fx)), min(Y1, max(Y0, pos[a][1] + fy)))

    R = 0.016

    def glow_node(x, y, color, r=R, ring=None):
        for mult, a in ((3.4, 0.05), (2.4, 0.10), (1.7, 0.18)):
            ax.add_patch(mpatches.Circle((x, y), r * mult, color=color, alpha=a, lw=0, zorder=3))
        ax.add_patch(mpatches.Circle((x, y), r, facecolor=color, edgecolor="#ffffff",
                                     lw=1.1, alpha=0.97, zorder=5))
        if ring:
            ax.add_patch(mpatches.Circle((x, y), r * 1.75, facecolor="none",
                                         edgecolor=ring, lw=2.2, alpha=0.95, zorder=5))
            ax.add_patch(mpatches.Circle((x, y), r * 2.6, facecolor="none",
                                         edgecolor=ring, lw=1.0, alpha=0.35, zorder=5))

    def glow_edge(p0, p1):
        for m, a in ((4.0, 0.06), (2.2, 0.16)):
            ax.annotate("", xy=p1, xytext=p0, xycoords="axes fraction", textcoords="axes fraction",
                        arrowprops=dict(arrowstyle="-", connectionstyle="arc3,rad=0.10",
                                        color=CYAN, lw=2.6 * m, alpha=a, shrinkA=22, shrinkB=26), zorder=2)
        ax.annotate("", xy=p1, xytext=p0, xycoords="axes fraction", textcoords="axes fraction",
                    arrowprops=dict(arrowstyle="-|>", mutation_scale=26,
                                    connectionstyle="arc3,rad=0.10",
                                    color=CYAN, lw=2.6, alpha=0.98, shrinkA=22, shrinkB=26), zorder=4)

    for a, b in edges:
        pa, pb = pos[a], pos[b]
        ax.plot([pa[0], pb[0]], [pa[1], pb[1]], color=EDGE, lw=1.0, alpha=0.5, zorder=1,
                solid_capstyle="round")
    for i in range(len(path_node) - 1):
        glow_edge(pos[path_node[i]], pos[path_node[i + 1]])

    for n in names:
        x, y = pos[n]
        if n == root:
            glow_node(x, y, RED, r=R * 1.5)
            ax.text(x, y - R * 3.4, n, color="#ffb3bc", fontsize=15, ha="center", va="top",
                    weight="bold", zorder=7,
                    path_effects=[withStroke(linewidth=3, foreground="#5c0e16")])
            ax.text(x, y + R * 3.0, "ROOT CAUSE", color="#ff8a94", fontsize=13, ha="center",
                    va="bottom", weight="bold", zorder=7,
                    path_effects=[withStroke(linewidth=3, foreground="#5c0e16")])
        elif n in path_set:
            glow_node(x, y, CYAN, r=R * 1.12, ring=AMBER if n in alerts else None)
            ax.text(x, y - R * 2.6, n, color=TXT, fontsize=13.5, ha="center", va="top", zorder=7,
                    path_effects=[withStroke(linewidth=2.6, foreground="#0a0e1a")])
        elif n in alerts:
            glow_node(x, y, NODE, ring=AMBER)
            ax.text(x, y - R * 2.6, n, color=TXT, fontsize=13.5, ha="center", va="top", zorder=7,
                    path_effects=[withStroke(linewidth=2.6, foreground="#0a0e1a")])
        else:
            glow_node(x, y, NODE)
            ax.text(x, y - R * 2.2, n, color="#aeb9d0", fontsize=12, ha="center", va="top", zorder=7,
                    path_effects=[withStroke(linewidth=2.4, foreground="#0a0e1a")])

    ax.text(0.985, 0.972, "amber ring = paging alert      cyan = hop path      red = root cause",
            color="#8fa0bd", fontsize=13, ha="right", va="top", zorder=7,
            path_effects=[withStroke(linewidth=2.4, foreground="#0a0e1a")])

    chg_id, chg_type = data["change"]
    cap = (f"{caption_id} propagation path:  "
           + " \u2192 ".join(path_node)
           + (f"   ({chg_id}, {chg_type})" if chg_id else ""))
    bx, by, bw, bh = 0.5 - 0.33, 0.022, 0.66, 0.052
    ax.add_patch(mpatches.FancyBboxPatch((bx, by), bw, bh,
                                         boxstyle="round,pad=0.008,rounding_size=0.012",
                                         facecolor="#101828", edgecolor="#2c3e5d", lw=1.2, zorder=8))
    ax.text(0.5, by + bh / 2, cap, color=TXT, fontsize=15.5, ha="center", va="center", zorder=9)

    fig.savefig(out, facecolor=BG)
    print(f"wrote {out}  ({len(names)} services, {len(edges)} CALLS edges, "
          f"{len(alerts)} paging, root={root}, path={' -> '.join(path_node)})")


def main() -> None:
    ap = argparse.ArgumentParser(description="Render the neon hero graph from the .rl world")
    ap.add_argument("--incident", default="INC-0001")
    ap.add_argument("--out", default=str(ROOT / "docs" / "graph_hero.png"))
    ap.add_argument("--path", default="",
                    help="comma-separated agent-cited path, e.g. api-gateway,orders-svc,payments-svc")
    args = ap.parse_args()

    db = RelateGraph(settings.store_path)
    data = load_showcase(db, args.incident)
    if args.path:
        path_node = [p.strip() for p in args.path.split(",") if p.strip()]
    else:
        path_node = default_path(db, args.incident, data)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    render(data, path_node, out, args.incident)


if __name__ == "__main__":
    main()
