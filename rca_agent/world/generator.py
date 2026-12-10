"""Synthetic world generator: "ShopMart", an e-commerce company that doesn't exist.

Produces a self-consistent world with *ground truth*:

* ~30 nodes (20 internal services + shared infra/SaaS) and ~50 CALLS edges
* 90 days of deploy history across 5 teams
* 30 incidents: a root cause (a specific deploy) is injected 15-60 min before
  onset, symptoms propagate UPSTREAM through the dependency graph, so the
  services that page loudest are usually NOT the broken one.

Because every incident ships with ground truth, the agent can be evaluated
numerically - the thing that separates a portfolio project from a demo.

Outputs (under --data-dir):
    world.json      topology (services, teams, edges)
    ops.json        deploys, alerts, log lines, incidents (ground truth included)
    incidents.json  human-readable incident specs with ground truth
    meta.json       counts

Both JSON files are loaded into ONE embedded Relate store by
scripts/build_world.py - one .rl file holds the whole world.
"""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rca_agent.schema import GroundTruth
from rca_agent.utils import TS_FMT, fmt_ts, parse_ts

HORIZON_START = "2025-09-01T00:00:00Z"
HORIZON_DAYS = 90

TEAMS = {
    "storefront": "Priya Nair",
    "payments": "Daniel Okafor",
    "commerce": "Mei Chen",
    "platform": "Sofia Reyes",
    "data": "Arjun Mehta",
}

# (name, team, tier, slo_p99_ms) - internal services
INTERNAL_SERVICES = [
    ("shop-web", "storefront", "critical", 800),
    ("api-gateway", "platform", "critical", 300),
    ("checkout-svc", "storefront", "critical", 1200),
    ("cart-svc", "storefront", "high", 500),
    ("orders-svc", "commerce", "critical", 800),
    ("payments-svc", "payments", "critical", 1500),
    ("fraud-svc", "payments", "high", 600),
    ("billing-svc", "payments", "medium", 1000),
    ("inventory-svc", "commerce", "critical", 700),
    ("catalog-svc", "commerce", "high", 400),
    ("pricing-svc", "commerce", "high", 300),
    ("shipping-svc", "commerce", "medium", 900),
    ("user-svc", "platform", "high", 400),
    ("auth-svc", "platform", "critical", 250),
    ("notifications-svc", "platform", "medium", 600),
    ("email-svc", "platform", "low", 1500),
    ("search-svc", "storefront", "high", 500),
    ("recommendations-svc", "data", "medium", 800),
    ("risk-svc", "data", "high", 700),
    ("analytics-worker", "data", "low", 5000),
]

EXTERNAL_SERVICES = [
    "redis-cache", "kafka-bus", "postgres-users", "postgres-orders",
    "postgres-payments", "postgres-catalog", "elasticsearch",
    "stripe-api", "sendgrid-api", "sms-gateway",
]

# (from, to, kind, criticality): from DEPENDS ON to
EDGES = [
    ("shop-web", "api-gateway", "sync", 1.0),
    ("api-gateway", "checkout-svc", "sync", 1.0),
    ("api-gateway", "cart-svc", "sync", 0.8),
    ("api-gateway", "user-svc", "sync", 0.7),
    ("api-gateway", "orders-svc", "sync", 0.9),
    ("api-gateway", "search-svc", "sync", 0.7),
    ("api-gateway", "auth-svc", "sync", 0.9),
    ("checkout-svc", "cart-svc", "sync", 0.9),
    ("checkout-svc", "pricing-svc", "sync", 0.9),
    ("checkout-svc", "payments-svc", "sync", 1.0),
    ("checkout-svc", "risk-svc", "sync", 0.8),
    ("checkout-svc", "inventory-svc", "sync", 0.9),
    ("checkout-svc", "redis-cache", "sync", 0.7),
    ("cart-svc", "pricing-svc", "sync", 0.8),
    ("cart-svc", "catalog-svc", "sync", 0.8),
    ("cart-svc", "redis-cache", "sync", 0.7),
    ("orders-svc", "payments-svc", "sync", 1.0),
    ("orders-svc", "inventory-svc", "sync", 0.9),
    ("orders-svc", "shipping-svc", "async", 0.7),
    ("orders-svc", "notifications-svc", "async", 0.6),
    ("orders-svc", "postgres-orders", "sync", 0.9),
    ("payments-svc", "fraud-svc", "sync", 0.9),
    ("payments-svc", "stripe-api", "sync", 1.0),
    ("payments-svc", "postgres-payments", "sync", 0.9),
    ("payments-svc", "kafka-bus", "async", 0.6),
    ("billing-svc", "payments-svc", "sync", 0.8),
    ("fraud-svc", "risk-svc", "sync", 0.7),
    ("fraud-svc", "redis-cache", "sync", 0.6),
    ("inventory-svc", "catalog-svc", "sync", 0.7),
    ("inventory-svc", "postgres-orders", "sync", 0.9),
    ("catalog-svc", "postgres-catalog", "sync", 0.9),
    ("catalog-svc", "elasticsearch", "sync", 0.8),
    ("catalog-svc", "redis-cache", "sync", 0.6),
    ("pricing-svc", "catalog-svc", "sync", 0.9),
    ("pricing-svc", "redis-cache", "sync", 0.6),
    ("shipping-svc", "kafka-bus", "async", 0.6),
    ("user-svc", "postgres-users", "sync", 0.9),
    ("user-svc", "redis-cache", "sync", 0.7),
    ("auth-svc", "user-svc", "sync", 0.9),
    ("auth-svc", "redis-cache", "sync", 0.8),
    ("notifications-svc", "email-svc", "sync", 0.7),
    ("notifications-svc", "sms-gateway", "sync", 0.7),
    ("notifications-svc", "kafka-bus", "async", 0.5),
    ("email-svc", "sendgrid-api", "sync", 0.8),
    ("search-svc", "elasticsearch", "sync", 0.9),
    ("search-svc", "catalog-svc", "sync", 0.7),
    ("recommendations-svc", "kafka-bus", "async", 0.6),
    ("recommendations-svc", "catalog-svc", "sync", 0.8),
    ("recommendations-svc", "user-svc", "sync", 0.6),
    ("risk-svc", "kafka-bus", "async", 0.7),
    ("risk-svc", "postgres-users", "sync", 0.8),
    ("risk-svc", "redis-cache", "sync", 0.5),
    ("analytics-worker", "kafka-bus", "async", 0.4),
]

CHANGE_TYPES = ["code_release", "config_change", "dependency_upgrade", "migration", "infra_change"]

ROOT_ERROR_TEMPLATES = {
    "config_change": [
        "connection pool exhausted: active={m}/{m}, request timed out after 30000ms",
        "HikariPool-1 - Connection is not available; pending queue size {q}",
        "pool max size was reduced to {m}; acquire wait time now {w}ms",
    ],
    "dependency_upgrade": [
        "OutOfMemoryError: GC overhead limit exceeded (heap 97% used)",
        "regression in upgraded lib {ver}: unbounded cache growth detected",
        "new client {ver} leaks sockets: fd count at {n}",
    ],
    "code_release": [
        "NullPointerError in {cls}.handle (release {rel}): unexpected null for field '{f}'",
        "regression in hot path since release {rel}: p99 internal latency x{mult}",
        "release {rel} deadlocks under load: {k} threads stuck",
    ],
    "migration": [
        "query on table '{t}' took {s}s (missing index after migration {mig})",
        "lock contention on '{t}': {k} waiting queries, rollback stuck",
        "migration {mig} doubled table scan time on '{t}'",
    ],
    "latent_regression": [
        "recurring connection pool leak detected; acquire wait exceeded {ms}ms",
        "latent memory growth triggered GC pause ({ms}ms) without recent deploy",
    ],
    "infra_change": [
        "cgroup CPU throttling: usage 99% of limit ({lim} cores)",
        "OOMKilled: container restarted {k} times in 10m",
        "infra change removed local SSD cache: disk reads at {n} IOPS",
    ],
}

EXTERNAL_ROOT_TEMPLATES = {
    "redis-cache": [
        "maxmemory limit reached: evictions spiking ({e}/min)",
        "replication lag {s}s on redis-cache shard 2",
        "slowlog flooded: {k} commands over 10ms",
    ],
    "kafka-bus": [
        "consumer group lag {l} on topic '{t}' (rebalance storm)",
        "broker disk pressure: produce throttled for {k} clients",
    ],
}

CALLER_LOG_TEMPLATES = [
    ("WARN", "latency to {down} p99 {ms}ms exceeds budget"),
    ("WARN", "slow upstream: {down} responded in {ms}ms"),
    ("ERROR", "timeout calling {down} after {ms}ms"),
    ("ERROR", "upstream {down} returned 503 after {ms}ms (circuit breaker half-open)"),
    ("ERROR", "retries exhausted for {down}: {k} attempts failed"),
]
CALLER_NEUTRAL = [
    "request handled normally",
    "cache hit ratio {pct}%",
    "background job finished in {ms}ms",
    "healthcheck ok",
]

BG_DEPLOY_DESCRIPTIONS = {
    "code_release": ["Release v{rel}: minor fixes and telemetry", "Release v{rel}: feature flag cleanup"],
    "config_change": ["Tune log level to INFO", "Bump connection pool from 20 to 30", "Enable request sampling at 5%"],
    "dependency_upgrade": ["Upgrade {lib} to {ver}", "Patch security advisory in {lib}"],
    "migration": ["Migration M-{n}: add column {col} to {table}", "Migration M-{n}: backfill {table}.region"],
    "infra_change": ["Rotate TLS certificates", "Resize node pool 4 -> 6 nodes"],
}

LIBS = ["jackson-databind", "requests", "grpc-java", "redis-py", " psycopg2", "express"]
TABLES = ["orders", "payments", "users", "catalog_items", "shipments"]

# Root-cause rotation for the 29 non-showcase incidents (sums to 29).
ROOT_ROTATION = [
    "payments-svc", "risk-svc", "inventory-svc",      # 3
    "catalog-svc", "pricing-svc", "fraud-svc",        # 3
    "redis-cache", "kafka-bus", "search-svc",         # 3
    "notifications-svc", "user-svc", "auth-svc",      # 3
    "payments-svc", "inventory-svc", "catalog-svc",   # 3
    "risk-svc", "redis-cache", "pricing-svc",         # 3
    "fraud-svc", "search-svc", "kafka-bus",           # 3
    "user-svc", "notifications-svc", "auth-svc",      # 3
    "payments-svc", "inventory-svc", "catalog-svc",   # 3
    "risk-svc", "auth-svc",                           # 2
]


class Collector:
    """Accumulates ops rows in memory; generate_world() dumps them to ops.json.

    Same method names as the old SQLite OpsStore write-side, so the builder
    code below does not care where the rows end up.
    """

    def __init__(self) -> None:
        self.deploys: list[dict] = []
        self.alerts: list[dict] = []
        self.log_lines: list[dict] = []
        self.incidents: list[dict] = []
        self._log_seq = 0

    def add_deploy(self, **row) -> None:
        self.deploys.append(dict(row))

    def add_alert(self, **row) -> None:
        self.alerts.append(dict(row))

    def add_log(self, incident_id: str, service: str, ts: str, level: str, message: str) -> None:
        self._log_seq += 1
        self.log_lines.append({
            "id": self._log_seq, "incident_id": incident_id, "service": service,
            "ts": ts, "level": level, "message": message,
        })

    def add_incident(self, incident_id: str, onset_ts: str, ground_truth: dict,
                     propagation: list[str], showcase: bool) -> None:
        self.incidents.append({
            "incident_id": incident_id, "onset_ts": onset_ts,
            "ground_truth": ground_truth, "propagation": propagation,
            "showcase": showcase,
        })

    def commit(self) -> None:  # parity with the old SQLite store signature
        return None

    def count_logs(self) -> int:
        return len(self.log_lines)

    def to_json(self) -> dict:
        return {
            "deploys": self.deploys,
            "alerts": self.alerts,
            "log_lines": self.log_lines,
            "incidents": self.incidents,
        }


def _fmt(template: str, rng: random.Random) -> str:
    subs = {
        "m": rng.choice([5, 10, 16]),
        "q": rng.randint(20, 200),
        "w": rng.randint(1500, 29000),
        "ver": f"3.{rng.randint(1, 9)}.{rng.randint(0, 9)}",
        "n": rng.randint(500, 90000),
        "rel": f"2.{rng.randint(10, 40)}.{rng.randint(0, 9)}",
        "cls": rng.choice(["OrderValidator", "PaymentEnqueuer", "StockReserver", "PriceCalculator"]),
        "f": rng.choice(["amount", "currency", "sku", "userId"]),
        "mult": rng.choice([3, 4, 6, 8]),
        "k": rng.randint(4, 64),
        "t": rng.choice(TABLES),
        "s": f"{rng.uniform(4, 15):.1f}",
        "mig": f"M-{rng.randint(120, 189)}",
        "lim": rng.choice(["0.5", "1", "2"]),
        "e": rng.randint(800, 40000),
        "s2": rng.randint(2, 40),
        "l": rng.randint(20000, 900000),
        "ms": rng.randint(900, 30000),
        "pct": rng.randint(60, 98),
    }
    out = template
    for key, val in subs.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _caller_line(rng: random.Random, downstream: str, slo_ms: int) -> tuple[str, str]:
    level, template = rng.choice(CALLER_LOG_TEMPLATES)
    ms = max(int(slo_ms * rng.uniform(1.5, 12)), 800)
    msg = template.format(down=downstream, ms=ms, k=rng.randint(2, 6))
    if rng.random() < 0.4:  # some lines mention nothing - pure noise
        return "INFO", _fmt(rng.choice(CALLER_NEUTRAL), rng)
    return level, msg


class _WorldBuilder:
    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.start = parse_ts(HORIZON_START)
        self.end = self.start + timedelta(days=HORIZON_DAYS)
        self.change_seq = 1000
        self.caller_map: dict[str, list[str]] = {}
        for a, b, _k, _c in EDGES:
            self.caller_map.setdefault(b, []).append(a)

    def next_change_id(self) -> str:
        self.change_seq += 1
        return f"CHG-{self.change_seq}"

    def random_ts(self, lo_minutes: int, hi_minutes: int) -> str:
        """Random timestamp between lo and hi minutes from horizon start."""
        minutes = self.rng.randint(lo_minutes, hi_minutes)
        return fmt_ts(self.start + timedelta(minutes=minutes))

    def random_onset(self) -> str:
        lo = 60 * 24 * 3          # 3 days in
        hi = 60 * 24 * (HORIZON_DAYS - 1)
        return self.random_ts(lo, hi)

    def build_services_and_edges(self) -> tuple[list[dict], list[dict]]:
        services = [
            {"name": n, "kind": "internal", "team": t, "tier": tier, "slo_p99_ms": slo}
            for n, t, tier, slo in INTERNAL_SERVICES
        ]
        services += [{"name": n, "kind": "external", "team": "external", "tier": "high", "slo_p99_ms": 200} for n in EXTERNAL_SERVICES]
        edges = [
            {"from_service": a, "to_service": b, "kind": k, "criticality": c} for a, b, k, c in EDGES
        ]
        return services, edges

    def background_deploys(self) -> list[dict]:
        """~8 deploys/service over 90 days for internal services."""
        deploys = []
        authors = list(TEAMS.values())
        for name, team, _tier, _slo in INTERNAL_SERVICES:
            for _ in range(self.rng.randint(6, 10)):
                ctype = self.rng.choices(CHANGE_TYPES, weights=[50, 15, 15, 10, 10])[0]
                desc_tpl = self.rng.choice(BG_DEPLOY_DESCRIPTIONS[ctype])
                desc = desc_tpl.format(
                    rel=f"1.{self.rng.randint(0, 60)}.{self.rng.randint(0, 9)}",
                    lib=self.rng.choice(LIBS).strip(),
                    ver=f"2.{self.rng.randint(0, 9)}.{self.rng.randint(0, 9)}",
                    n=self.rng.randint(1, 119),
                    col=self.rng.choice(["region", "trace_id", "updated_at"]),
                    table=self.rng.choice(TABLES),
                )
                deploys.append({
                    "change_id": self.next_change_id(),
                    "service": name,
                    "ts": self.random_ts(0, 60 * 24 * HORIZON_DAYS),
                    "author": self.rng.choice(authors),
                    "change_type": ctype,
                    "description": desc,
                    "risk": "low" if ctype == "code_release" else "medium",
                })
        return deploys

    def pick_loud_services(self, root: str) -> tuple[list[str], list[str]]:
        """Direct callers that will alert (loud), plus optional 2-hop caller."""
        direct = sorted(set(self.caller_map.get(root, [])))
        if not direct:
            raise ValueError(f"Root {root} has no callers")
        k = min(len(direct), self.rng.choice([2, 2, 3]))
        loud = self.rng.sample(direct, k)
        two_hop: list[str] = []
        if self.rng.random() < 0.4:
            candidates = [c for d in loud for c in self.caller_map.get(d, []) if c not in loud and c != root]
            if candidates:
                two_hop.append(self.rng.choice(sorted(set(candidates))))
        return loud, two_hop

    def root_deploy(self, root: str, onset: str, change_type: str | None = None) -> dict:
        ctype = change_type or self.rng.choices(
            CHANGE_TYPES, weights=[20, 30, 20, 15, 15]
        )[0]
        if root in EXTERNAL_ROOT_TEMPLATES:
            ctype = self.rng.choice(["infra_change", "config_change"])
        desc_tpl = self.rng.choice(BG_DEPLOY_DESCRIPTIONS[ctype])
        desc = desc_tpl.format(
            rel=f"3.{self.rng.randint(0, 9)}.{self.rng.randint(0, 9)}",
            lib=self.rng.choice(LIBS).strip(),
            ver=f"4.{self.rng.randint(0, 5)}.{self.rng.randint(0, 9)}",
            n=self.rng.randint(120, 189),
            col=self.rng.choice(["region", "trace_id", "updated_at"]),
            table=self.rng.choice(TABLES),
        )
        deploy_ts = fmt_ts(parse_ts(onset) - timedelta(minutes=self.rng.randint(15, 60)))
        return {
            "change_id": self.next_change_id(),
            "service": root,
            "ts": deploy_ts,
            "author": self.rng.choice(list(TEAMS.values())),
            "change_type": ctype,
            "description": desc,
            "risk": "high",
        }

    def emit_logs_and_alerts(
        self,
        ops: OpsStore,
        incident_id: str,
        onset: str,
        root: str,
        root_deploy: dict,
        loud: list[str],
        two_hop: list[str],
    ) -> list[str]:
        """Write log lines + alerts for one incident window; returns alerting services."""
        root_templates = EXTERNAL_ROOT_TEMPLATES.get(root, ROOT_ERROR_TEMPLATES[root_deploy["change_type"]])
        start = parse_ts(onset) - timedelta(minutes=20)
        end = parse_ts(onset) + timedelta(minutes=15)

        # Root service: error burst, clearly distinctive messages.
        ts = start
        while ts <= end:
            if ts >= parse_ts(root_deploy["ts"]) - timedelta(minutes=5):
                burst = self.rng.randint(2, 5)
                for _ in range(burst):
                    ops.add_log(incident_id, root, fmt_ts(ts), "ERROR", _fmt(self.rng.choice(root_templates), self.rng))
            elif self.rng.random() < 0.4:
                ops.add_log(incident_id, root, fmt_ts(ts), "INFO", _fmt(self.rng.choice(CALLER_NEUTRAL), self.rng))
            ts += timedelta(minutes=1)

        # Loud callers: symptoms upstream; ~40% mention the failing downstream.
        failing_of = {d: root for d in loud}
        for d in two_hop:
            path_down = next(
                (x for x in self.caller_map.get(d, []) if x in loud), root
            )
            failing_of[d] = path_down
        slo_by_name = {n: slo for n, _t, _tier, slo in INTERNAL_SERVICES}
        for caller in loud + two_hop:
            ts = start
            while ts <= end:
                if ts >= parse_ts(onset) - timedelta(minutes=5):
                    n_lines = self.rng.randint(1, 3)
                    for _ in range(n_lines):
                        level, msg = _caller_line(self.rng, failing_of[caller], slo_by_name.get(caller, 500))
                        ops.add_log(incident_id, caller, fmt_ts(ts), level, msg)
                elif self.rng.random() < 0.3:
                    ops.add_log(incident_id, caller, fmt_ts(ts), "INFO", _fmt(self.rng.choice(CALLER_NEUTRAL), self.rng))
                ts += timedelta(minutes=1)

        # Alerts: loud callers page hard near onset; root stays subtle 30% of time.
        alerting = list(loud + two_hop)
        for caller in loud + two_hop:
            for _ in range(self.rng.randint(2, 3)):
                ts = fmt_ts(parse_ts(onset) - timedelta(minutes=self.rng.randint(1, 4)))
                slo = slo_by_name.get(caller, 500)
                if self.rng.random() < 0.6:
                    value = int(slo * self.rng.uniform(2.5, 6))
                    severity = "critical" if value > 3 * slo else "high"
                    ops.add_alert(incident_id=incident_id, ts=ts, service=caller, metric="p99_latency_ms",
                                  value=value, severity=severity,
                                  message=f"{caller} p99 latency {value}ms > SLO {slo}ms (page)")
                else:
                    value = round(self.rng.uniform(8, 45), 1)
                    severity = "critical" if value > 25 else "high"
                    ops.add_alert(incident_id=incident_id, ts=ts, service=caller, metric="error_rate_pct",
                                  value=value, severity=severity,
                                  message=f"error rate {value}% on {caller} (5xx spike)")
        if self.rng.random() < 0.3:
            slo_root = slo_by_name.get(root, 300)
            value = int(slo_root * self.rng.uniform(1.1, 1.4))
            ops.add_alert(incident_id=incident_id, ts=fmt_ts(parse_ts(onset) + timedelta(minutes=1)),
                          service=root, metric="p99_latency_ms", value=value, severity="low",
                          message=f"{root} p99 latency {value}ms slightly above SLO {slo_root}ms (ticket only)")
        return alerting

    def distractor_deploys(self, onset: str, avoid: set[str]) -> list[dict]:
        """1-2 unrelated deploys inside the correlation window - realistic noise."""
        out = []
        pool = [n for n, _t, _tier, _slo in INTERNAL_SERVICES if n not in avoid]
        for _ in range(self.rng.randint(1, 2)):
            svc = self.rng.choice(pool)
            ctype = self.rng.choice(CHANGE_TYPES)
            out.append({
                "change_id": self.next_change_id(),
                "service": svc,
                "ts": fmt_ts(parse_ts(onset) - timedelta(minutes=self.rng.randint(20, 85))),
                "author": self.rng.choice(list(TEAMS.values())),
                "change_type": ctype,
                "description": self.rng.choice(BG_DEPLOY_DESCRIPTIONS[ctype]).format(
                    rel=f"1.{self.rng.randint(0, 60)}.{self.rng.randint(0, 9)}",
                    lib=self.rng.choice(LIBS).strip(),
                    ver=f"2.{self.rng.randint(0, 9)}.0", n=self.rng.randint(1, 119),
                    col="trace_id", table=self.rng.choice(TABLES)),
                "risk": "medium",
            })
        return out


def generate_world(seed: int = 42, n_incidents: int = 30, data_dir: str | Path = "data", quiet: bool = False) -> dict:
    rng_master = random.Random(seed)
    builder = _WorldBuilder(seed)
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)

    services, edges = builder.build_services_and_edges()
    world = {
        "teams": [{"name": t, "on_call": o} for t, o in TEAMS.items()],
        "services": services,
        "edges": edges,
        "horizon": {"start": HORIZON_START, "days": HORIZON_DAYS},
    }

    ops = Collector()

    # --- 90 days of background deploy history (the CD noise floor) ------------ #
    for deploy in builder.background_deploys():
        ops.add_deploy(**deploy)

    # --- showcase incident: fixed, dramatic, 2-hop propagation ---------------- #
    showcase_onset = "2025-10-14T09:12:00Z"
    incidents: list[dict] = []

    def make_incident(incident_id: str, root: str, onset: str, change_type: str | None = None,
                      showcase: bool = False) -> dict:
        deploy = builder.root_deploy(root, onset, change_type)
        if showcase:  # keep the showcase story coherent: pool-size experiment
            deploy["description"] = "Reduce HikariCP max pool size from 50 to 10 (cost experiment)"
        ops.add_deploy(**deploy)
        loud, two_hop = ([ "checkout-svc", "api-gateway"], []) if showcase else builder.pick_loud_services(root)
        avoid = set(loud + two_hop + [root])
        for d in builder.distractor_deploys(onset, avoid):
            ops.add_deploy(**d)
        alerting = builder.emit_logs_and_alerts(ops, incident_id, onset, root, deploy, loud, two_hop)
        ground_truth = GroundTruth(
            root_cause_service=root,
            change_id=deploy["change_id"],
            change_type=deploy["change_type"],
            propagation_path=[root] + loud,
        )
        ops.add_incident(incident_id, onset, ground_truth.model_dump(), ground_truth.propagation_path, showcase)
        spec = {
            "incident_id": incident_id,
            "onset_ts": onset,
            "ground_truth": ground_truth.model_dump(),
            "alerting_services": alerting,
            "root_deploy": deploy,
            "showcase": showcase,
        }
        ops.commit()
        return spec

    incidents.append(make_incident("INC-0001", "payments-svc", showcase_onset,
                                   change_type="config_change", showcase=True))
    ops.add_log("INC-0001", "payments-svc", fmt_ts(parse_ts(showcase_onset) - timedelta(minutes=41)),
                "ERROR", "pool max size was reduced to 10; acquire wait time now 27000ms")

    roots = ROOT_ROTATION.copy()
    rng_master.shuffle(roots)
    for i in range(1, n_incidents):
        incident_id = f"INC-{i + 1:04d}"
        root = roots[(i - 1) % len(roots)]
        onset = builder.random_onset()
        incidents.append(make_incident(incident_id, root, onset))

    # --- adversarial silent-regression incidents (Cold fails, Warm memory wins) --- #
    if n_incidents >= 30:
        adv_roots = ["payments-svc", "fraud-svc", "catalog-svc", "user-svc", "notifications-svc", "risk-svc"]
        for idx, root in enumerate(adv_roots, start=n_incidents + 1):
            incident_id = f"INC-{idx:04d}"
            onset = builder.random_onset()
            loud, two_hop = builder.pick_loud_services(root)
            # Pick a decoy downstream/sibling service (not primary, not root) that gets a plausible config_change
            primary_loud = loud[0] if loud else "api-gateway"
            # Pick a real downstream neighbor of loud services (other than root) so localize() finds it
            downstream_neighbors = [
                to_s for from_s, to_s, _k, _c in EDGES
                if from_s in set(loud) and to_s not in set(loud) and to_s != root
            ]
            decoy_pool = downstream_neighbors or [
                s for s, _t, _tier, _slo in INTERNAL_SERVICES if s not in {root, primary_loud}
            ]
            decoy_svc = decoy_pool[idx % len(decoy_pool)]
            decoy_deploy = builder.root_deploy(decoy_svc, onset, change_type="config_change")
            ops.add_deploy(**decoy_deploy)
            # Emit ERROR logs on the true culprit `root` (latent regression, no deploy)
            silent_deploy = {"change_id": "", "ts": fmt_ts(parse_ts(onset) - timedelta(minutes=30)), "change_type": "latent_regression", "description": "latent connection/memory leak"}
            builder.emit_logs_and_alerts(ops, incident_id, onset, root, silent_deploy, loud, two_hop)
            gt = GroundTruth(
                root_cause_service=root,
                change_id="",
                change_type="latent_regression",
                propagation_path=[root] + loud,
            )
            ops.add_incident(incident_id, onset, gt.model_dump(), gt.propagation_path, False)
            incidents.append({
                "incident_id": incident_id,
                "onset_ts": onset,
                "ground_truth": gt.model_dump(),
                "alerting_services": loud,
                "root_deploy": silent_deploy,
                "showcase": False,
                "adversarial": True,
            })
            ops.commit()

    # --- persist --------------------------------------------------------------- #
    (data_dir / "world.json").write_text(json.dumps(world, indent=2), encoding="utf-8")
    (data_dir / "ops.json").write_text(json.dumps(ops.to_json()), encoding="utf-8")
    (data_dir / "incidents.json").write_text(json.dumps(incidents, indent=2), encoding="utf-8")
    meta = {
        "seed": seed,
        "services": len(services),
        "internal_services": len(INTERNAL_SERVICES),
        "edges": len(edges),
        "incidents": len(incidents),
        "log_lines": ops.count_logs(),
        "horizon": world["horizon"],
    }
    (data_dir / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    if not quiet:
        print(json.dumps(meta, indent=2))
    return meta


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate the synthetic ShopMart world")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--incidents", type=int, default=30)
    parser.add_argument("--data-dir", default=str(Path(__file__).resolve().parents[1] / "data"))
    args = parser.parse_args()
    generate_world(seed=args.seed, n_incidents=args.incidents, data_dir=args.data_dir)
