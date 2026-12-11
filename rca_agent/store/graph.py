"""One embedded store: Relate holds the ENTIRE world AND the agent's memory.

Relate (by Neo4j) is an embedded Cypher engine - it runs inside this Python
process and persists to a single ``.rl`` file. There is no second database:

    (:Service)-[:CALLS]->(:Service)          topology (the dependency graph)
    (:Service)-[:OWNED_BY]->(:Team)          ownership
    (:Deploy)-[:SHIPPED]->(:Service)         CD history (90 days)
    (:Incident)-[:HAS_ALERT]->(:Alert)       monitoring alerts per incident
    (:Alert)-[:ON]->(:Service)
    (:Incident)-[:HAS_LOG]->(:LogLine)       log lines per incident window
    (:LogLine)-[:FROM]->(:Service)
    (:Incident)-[:ROOT_CAUSE]->(:Service)    ground truth (inspectable!)
    (:Case)-[:BLAMES]->(:Service)            the agent's memory of solved cases
    (:Case)-[:ABOUT]->(:Incident)

Edge convention: ``(a)-[:CALLS]->(b)`` means *a depends on b* - if b breaks,
symptoms appear upstream on a, so the loudest pager is usually a victim.

Everything lives in one file judges can open and inspect. No server, no signup.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from rca_agent.utils import now_iso


class RelateGraph:
    """Relate-backed store: world + ops + memory in a single .rl file."""

    def __init__(self, db_path: Path):
        try:
            import relate
        except ImportError as exc:  # pragma: no cover
            raise RuntimeError(
                "relate-db is not installed. Run: pip install relate-db"
            ) from exc
        db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._relate = relate
        self.db_path = db_path
        self._db = relate.connect(str(db_path))

    # ------------------------------------------------------------------ #
    # seeding: the whole generated world into ONE store                   #
    # ------------------------------------------------------------------ #
    def load_world(self, world: dict, ops: dict) -> dict:
        """Wipe and load services, teams, CALLS edges, deploys, incidents,
        alerts and log lines. Returns counts()."""
        self._db.execute("MATCH (n) DETACH DELETE n")

        self._db.execute(
            "UNWIND $rows AS r MERGE (t:Team {name: r.name}) SET t.on_call = r.on_call",
            {"rows": world["teams"]},
        )
        self._db.execute(
            """
            UNWIND $rows AS r
            MERGE (s:Service {name: r.name})
            SET s.kind = r.kind, s.team = r.team, s.tier = r.tier, s.slo_p99_ms = r.slo_p99_ms
            WITH s WHERE s.team <> 'external'
            MATCH (t:Team {name: s.team})
            MERGE (s)-[:OWNED_BY]->(t)
            """,
            {"rows": world["services"]},
        )
        self._db.execute(
            """
            UNWIND $rows AS r
            MATCH (a:Service {name: r.from_service})
            MATCH (b:Service {name: r.to_service})
            MERGE (a)-[c:CALLS]->(b)
            SET c.kind = r.kind, c.criticality = r.criticality
            """,
            {"rows": world["edges"]},
        )
        self._db.execute(
            """
            UNWIND $rows AS r
            MATCH (s:Service {name: r.service})
            MERGE (d:Deploy {change_id: r.change_id})
            SET d.ts = r.ts, d.author = r.author, d.change_type = r.change_type,
                d.description = r.description, d.risk = r.risk
            MERGE (d)-[:SHIPPED]->(s)
            """,
            {"rows": ops["deploys"]},
        )
        self._db.execute(
            """
            UNWIND $rows AS r
            MERGE (i:Incident {incident_id: r.incident_id})
            SET i.onset_ts = r.onset_ts, i.showcase = r.showcase,
                i.root_cause_service = r.root_cause_service,
                i.root_change_id = r.change_id,
                i.root_change_type = r.change_type,
                i.propagation_path = r.propagation_path
            WITH i MATCH (s:Service {name: i.root_cause_service})
            MERGE (i)-[:ROOT_CAUSE]->(s)
            """,
            {"rows": [
                {
                    "incident_id": inc["incident_id"],
                    "onset_ts": inc["onset_ts"],
                    "showcase": inc["showcase"],
                    "root_cause_service": inc["ground_truth"]["root_cause_service"],
                    "change_id": inc["ground_truth"]["change_id"],
                    "change_type": inc["ground_truth"]["change_type"],
                    "propagation_path": inc["ground_truth"]["propagation_path"],
                }
                for inc in ops["incidents"]
            ]},
        )
        alert_rows = [
            {**a, "alert_id": f"AL-{n:05d}"} for n, a in enumerate(ops["alerts"], start=1)
        ]
        self._db.execute(
            """
            UNWIND $rows AS r
            MATCH (i:Incident {incident_id: r.incident_id})
            MATCH (s:Service {name: r.service})
            CREATE (a:Alert {alert_id: r.alert_id, ts: r.ts, service: r.service,
                             metric: r.metric, value: r.value, severity: r.severity,
                             message: r.message})
            MERGE (i)-[:HAS_ALERT]->(a)
            MERGE (a)-[:ON]->(s)
            """,
            {"rows": alert_rows},
        )
        log_rows = [
            {**l, "log_id": f"LOG-{n:06d}"} for n, l in enumerate(ops["log_lines"], start=1)
        ]
        self._db.execute(
            """
            UNWIND $rows AS r
            MATCH (i:Incident {incident_id: r.incident_id})
            MATCH (s:Service {name: r.service})
            CREATE (l:LogLine {log_id: r.log_id, ts: r.ts, service: r.service,
                               level: r.level, message: r.message})
            MERGE (i)-[:HAS_LOG]->(l)
            MERGE (l)-[:FROM]->(s)
            """,
            {"rows": log_rows},
        )
        self._commit()
        return self.counts()

    def _commit(self) -> None:
        if getattr(self._db, "autocommit", True) is False:
            self._db.commit()

    # ------------------------------------------------------------------ #
    # reads used by the agent tools (all Cypher, all one store)           #
    # ------------------------------------------------------------------ #
    def counts(self) -> dict:
        """Simple per-label counts. (Deliberately NOT one chained-WITH query:
        Relate drops the row when a chained MATCH finds zero nodes, e.g. an
        empty Case memory.)"""
        out = {}
        for key, query in [
            ("services", "MATCH (s:Service) RETURN count(s) AS n"),
            ("calls", "MATCH ()-[c:CALLS]->() RETURN count(c) AS n"),
            ("deploys", "MATCH (d:Deploy) RETURN count(d) AS n"),
            ("incidents", "MATCH (i:Incident) RETURN count(i) AS n"),
            ("alerts", "MATCH (a:Alert) RETURN count(a) AS n"),
            ("log_lines", "MATCH (l:LogLine) RETURN count(l) AS n"),
            ("cases", "MATCH (c:Case) RETURN count(c) AS n"),
        ]:
            rec = self._db.execute(query).fetchone()
            out[key] = rec["n"] if rec else 0
        return out

    # -- incidents (ground truth included: it is a property of the graph) -- #
    def get_incident(self, incident_id: str) -> dict:
        rec = self._db.execute(
            "MATCH (i:Incident {incident_id: $iid}) "
            "RETURN i.incident_id AS incident_id, i.onset_ts AS onset_ts, "
            "i.showcase AS showcase, i.root_cause_service AS root_cause_service, "
            "i.root_change_id AS root_change_id, i.root_change_type AS root_change_type, "
            "i.propagation_path AS propagation_path LIMIT 1",
            {"iid": incident_id},
        ).fetchone()
        if not rec:
            raise KeyError(f"Unknown incident {incident_id}")
        row = dict(rec)
        row["showcase"] = bool(row.get("showcase"))
        row["ground_truth"] = {
            "root_cause_service": row.pop("root_cause_service"),
            "change_id": row.pop("root_change_id"),
            "change_type": row.pop("root_change_type"),
            "propagation_path": row.pop("propagation_path") or [],
        }
        # Live/webhook incidents may have no baked-in ground truth; fall back to a
        # human-verified Case so eval/feedback can treat it as ground truth.
        if not row["ground_truth"].get("root_cause_service"):
            case = self._db.execute(
                "MATCH (c:Case {incident_id: $iid}) "
                "WHERE coalesce(c.human_verified, false) = true "
                "RETURN c.root_cause_service AS root_cause_service, c.change_id AS change_id, "
                "c.change_type AS change_type, c.evidence_path AS evidence_path "
                "LIMIT 1",
                {"iid": incident_id},
            ).fetchone()
            if case:
                cd = dict(case)
                row["ground_truth"] = {
                    "root_cause_service": cd.get("root_cause_service"),
                    "change_id": cd.get("change_id"),
                    "change_type": cd.get("change_type"),
                    "propagation_path": cd.get("evidence_path") or [],
                }
        row["propagation"] = row["ground_truth"]["propagation_path"]
        return row

    def list_incidents(self) -> list[dict]:
        return list(self._db.execute(
            "MATCH (i:Incident) RETURN i.incident_id AS incident_id, "
            "i.onset_ts AS onset_ts, i.showcase AS showcase ORDER BY i.incident_id"
        ))

    def get_alerts(self, incident_id: str) -> list[dict]:
        return list(self._db.execute(
            "MATCH (:Incident {incident_id: $iid})-[:HAS_ALERT]->(a) "
            "RETURN a.ts AS ts, a.service AS service, a.metric AS metric, "
            "a.value AS value, a.severity AS severity, a.message AS message ORDER BY a.ts",
            {"iid": incident_id},
        ))

    def get_deploys(self, start_ts: str, end_ts: str, service: Optional[str] = None) -> list[dict]:
        cypher = (
            "MATCH (d:Deploy)-[:SHIPPED]->(s:Service) WHERE d.ts >= $start AND d.ts <= $end "
            + ("AND s.name = $svc " if service else "")
            + "RETURN d.change_id AS change_id, s.name AS service, d.ts AS ts, "
            "d.author AS author, d.change_type AS change_type, d.description AS description, "
            "d.risk AS risk ORDER BY d.ts"
        )
        params = {"start": start_ts, "end": end_ts}
        if service:
            params["svc"] = service
        return list(self._db.execute(cypher, params))

    def search_logs(
        self,
        incident_id: str,
        service: Optional[str] = None,
        level: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 30,
    ) -> list[dict]:
        cypher = "MATCH (:Incident {incident_id: $iid})-[:HAS_LOG]->(l) WHERE 1 = 1"
        params: dict = {"iid": incident_id, "lim": int(limit)}
        if service:
            cypher += " AND l.service = $svc"
            params["svc"] = service
        if level:
            cypher += " AND l.level = $lvl"
            params["lvl"] = level.upper()
        if keyword:
            cypher += " AND l.message CONTAINS $kw"
            params["kw"] = keyword
        cypher += (
            " RETURN l.log_id AS id, l.ts AS ts, l.service AS service, l.level AS level, "
            "l.message AS message ORDER BY l.ts, l.log_id LIMIT $lim"
        )
        return list(self._db.execute(cypher, params))

    def error_log_count(self, incident_id: str, service: str) -> int:
        rec = self._db.execute(
            "MATCH (:Incident {incident_id: $iid})-[:HAS_LOG]->(l) "
            "WHERE l.service = $svc AND l.level = 'ERROR' RETURN count(l) AS n",
            {"iid": incident_id, "svc": service},
        ).fetchone()
        return rec["n"] if rec else 0

    def count_logs(self) -> int:
        rec = self._db.execute("MATCH (l:LogLine) RETURN count(l) AS n").fetchone()
        return rec["n"] if rec else 0

    # -- topology (identical Cypher you would run on a full Neo4j server) -- #
    def all_services(self) -> list[dict]:
        return list(self._db.execute(
            "MATCH (s:Service) RETURN s.name AS name, s.kind AS kind, s.team AS team, "
            "s.tier AS tier, s.slo_p99_ms AS slo_p99_ms ORDER BY name"
        ))

    def get_service(self, name: str) -> Optional[dict]:
        return self._db.execute(
            "MATCH (s:Service {name: $name}) RETURN s.name AS name, s.kind AS kind, "
            "s.team AS team, s.tier AS tier, s.slo_p99_ms AS slo_p99_ms LIMIT 1",
            {"name": name},
        ).fetchone()

    def upstream(self, name: str) -> list[dict]:
        return list(self._db.execute(
            "MATCH (caller)-[c:CALLS]->(s:Service {name: $name}) "
            "RETURN caller.name AS name, caller.kind AS kind, caller.team AS team, "
            "caller.tier AS tier, caller.slo_p99_ms AS slo_p99_ms, "
            "c.criticality AS criticality ORDER BY caller.name",
            {"name": name},
        ))

    def downstream(self, name: str) -> list[dict]:
        return list(self._db.execute(
            "MATCH (s:Service {name: $name})-[c:CALLS]->(dep) "
            "RETURN dep.name AS name, dep.kind AS kind, dep.team AS team, "
            "dep.tier AS tier, dep.slo_p99_ms AS slo_p99_ms, "
            "c.kind AS edge_kind, c.criticality AS criticality ORDER BY dep.name",
            {"name": name},
        ))

    def shared_dependencies(self, names: list[str]) -> list[dict]:
        return list(self._db.execute(
            "MATCH (a:Service)-[:CALLS*1..2]->(d) "
            "WHERE a.name IN $names AND NOT d.name IN $names "
            "WITH d, count(DISTINCT a) AS users WHERE users >= 2 "
            "RETURN d.name AS name, d.kind AS kind, d.team AS team, users "
            "ORDER BY users DESC, name LIMIT 8",
            {"names": names},
        ))

    def find_path(self, from_service: str, to_service: str) -> list[str]:
        rec = self._db.execute(
            "MATCH p = shortestPath((a:Service {name: $from})-[:CALLS*1..5]->(b:Service {name: $to})) "
            "RETURN [n IN nodes(p) | n.name] AS path",
            {"from": from_service, "to": to_service},
        ).fetchone()
        return rec["path"] if rec else []

    # ------------------------------------------------------------------ #
    # the agent's memory: Cases it writes itself as it solves incidents   #
    # ------------------------------------------------------------------ #
    def remember_case(self, result: dict, incident_id: str, onset_ts: str, brain: str) -> dict:
        """Write one Case node + BLAMES/ABOUT edges. Called by the 'remember'
        node after every solved incident."""
        self._db.execute(
            """
            MERGE (c:Case {incident_id: $iid})
            SET c.root_cause_service = $svc, c.change_id = $chg, c.change_type = $ctype,
                c.confidence = $conf, c.evidence_path = $path, c.brain = $brain,
                c.onset_ts = $onset, c.ts = $now
            WITH c
            MATCH (s:Service {name: c.root_cause_service})
            MERGE (c)-[:BLAMES]->(s)
            WITH c MATCH (i:Incident {incident_id: c.incident_id})
            MERGE (c)-[:ABOUT]->(i)
            """,
            {
                "iid": incident_id,
                "svc": result.get("root_cause_service", "unknown"),
                "chg": result.get("change_id", ""),
                "ctype": result.get("change_type", ""),
                "conf": float(result.get("confidence", 0.0) or 0.0),
                "path": result.get("evidence_path", []),
                "brain": brain,
                "onset": onset_ts,
                "now": now_iso(),
            },
        )
        self._commit()
        return {
            "incident_id": incident_id,
            "root_cause_service": result.get("root_cause_service"),
            "change_id": result.get("change_id", ""),
            "change_type": result.get("change_type", ""),
            "confidence": result.get("confidence", 0.0),
        }

    def recall_cases(
        self,
        service: Optional[str] = None,
        change_type: Optional[str] = None,
        exclude_incident: Optional[str] = None,
        limit: int = 5,
        verified_only: bool = False,
    ) -> list[dict]:
        cypher = "MATCH (c:Case) WHERE 1 = 1"
        params: dict = {"lim": int(limit)}
        if service:
            cypher += " AND c.root_cause_service = $svc"
            params["svc"] = service
        if change_type:
            cypher += " AND c.change_type = $ctype"
            params["ctype"] = change_type
        if exclude_incident:
            cypher += " AND c.incident_id <> $cur"
            params["cur"] = exclude_incident
        if verified_only:
            cypher += " AND coalesce(c.human_verified, false) = true"
        cypher += (
            " RETURN c.incident_id AS incident_id, c.root_cause_service AS root_cause_service, "
            "c.change_id AS change_id, c.change_type AS change_type, c.confidence AS confidence, "
            "c.evidence_path AS evidence_path, c.ts AS ts, "
            "coalesce(c.human_verified, false) AS human_verified "
            "ORDER BY c.confidence DESC, c.incident_id ASC LIMIT $lim"
        )
        return list(self._db.execute(cypher, params))

    def case_count(self) -> int:
        rec = self._db.execute("MATCH (c:Case) RETURN count(c) AS n").fetchone()
        return rec["n"] if rec else 0

    def clear_memory(self) -> int:
        """Remove every Case (used by the 'cold' eval run). Returns removed count."""
        n = self.case_count()
        self._db.execute("MATCH (c:Case) DETACH DELETE c")
        self._commit()
        return n

    # ------------------------------------------------------------------ #
    # LIVE INGESTION: webhook-driven incidents land in the SAME store     #
    # ------------------------------------------------------------------ #
    def next_seq(self, prefix: str, label: str, prop: str) -> int:
        """One-up counter for generated ids like WEB-0007 / ALW-0012."""
        rec = self._db.execute(
            f"MATCH (n:{label}) WHERE n.{prop} STARTS WITH $prefix "
            "RETURN count(n) AS n",
            {"prefix": prefix},
        ).fetchone()
        base = rec["n"] if rec else 0
        return int(base) + 1

    def service_exists(self, name: str) -> bool:
        rec = self._db.execute(
            "MATCH (s:Service {name: $name}) RETURN count(s) AS n", {"name": name}
        ).fetchone()
        return bool(rec and rec["n"])

    def upsert_ingested_service(self, name: str) -> None:
        """A webhook may name a service the simulated world does not know yet.
        Create it as external/shared infra so topology walks still work."""
        self._db.execute(
            "MERGE (s:Service {name: $name}) "
            "SET s.kind = coalesce(s.kind, 'external'), "
            "    s.team = coalesce(s.team, 'external'), "
            "    s.tier = coalesce(s.tier, 'medium'), "
            "    s.slo_p99_ms = coalesce(s.slo_p99_ms, 500)",
            {"name": name},
        )

    def ingest_incident(
        self,
        incident_id: str,
        onset_ts: str,
        source: str,
        title: str = "",
        severity: str = "high",
    ) -> dict:
        """Create (or update) an Incident node that arrived via live ingestion.
        Ground-truth fields stay empty - nobody knows the root cause yet; the
        agent's verdict is stored on the Run audit node, not as fake truth."""
        self._db.execute(
            """
            MERGE (i:Incident {incident_id: $iid})
            SET i.onset_ts = $onset, i.source = $source, i.title = $title,
                i.severity = $severity,
                i.showcase = coalesce(i.showcase, false)
            """,
            {"iid": incident_id, "onset": onset_ts, "source": source,
             "title": title, "severity": severity},
        )
        self._commit()
        return {"incident_id": incident_id, "onset_ts": onset_ts, "source": source,
                "title": title, "severity": severity}

    def ingest_alert(
        self, incident_id: str, alert_id: str, ts: str, service: str,
        metric: str, value: float, severity: str, message: str,
    ) -> None:
        # NOTE: the service node is MERGEd on its own first - a relationship
        # pattern like MERGE (a)-[:ON]->(s:Service {name:...}) would create a
        # duplicate service node whenever the edge does not exist yet.
        self._db.execute(
            """
            MERGE (s:Service {name: $svc})
            ON CREATE SET s.kind = 'external', s.team = 'external',
                          s.tier = 'medium', s.slo_p99_ms = 500
            """,
            {"svc": service},
        )
        self._db.execute(
            """
            MATCH (i:Incident {incident_id: $iid})
            MATCH (s:Service {name: $svc})
            MERGE (a:Alert {alert_id: $aid})
            SET a.ts = $ts, a.service = $svc, a.metric = $metric, a.value = $val,
                a.severity = $sev, a.message = $msg
            MERGE (i)-[:HAS_ALERT]->(a)
            MERGE (a)-[:ON]->(s)
            """,
            {"iid": incident_id, "aid": alert_id, "ts": ts, "svc": service,
             "metric": metric, "val": float(value), "sev": severity, "msg": message},
        )

    def ingest_log(
        self, incident_id: str, log_id: str, ts: str, service: str,
        level: str, message: str,
    ) -> None:
        self._db.execute(
            """
            MERGE (s:Service {name: $svc})
            ON CREATE SET s.kind = 'external', s.team = 'external',
                          s.tier = 'medium', s.slo_p99_ms = 500
            """,
            {"svc": service},
        )
        self._db.execute(
            """
            MATCH (i:Incident {incident_id: $iid})
            MATCH (s:Service {name: $svc})
            MERGE (l:LogLine {log_id: $lid})
            SET l.ts = $ts, l.service = $svc, l.level = $lvl, l.message = $msg
            MERGE (i)-[:HAS_LOG]->(l)
            MERGE (l)-[:FROM]->(s)
            """,
            {"iid": incident_id, "lid": log_id, "ts": ts, "svc": service,
             "lvl": level, "msg": message},
        )
        self._commit()

    def ingest_deploy(
        self, change_id: str, ts: str, service: str, author: str,
        change_type: str, description: str, risk: str,
    ) -> bool:
        """Attach a change event (CD webhook) to the ingested service. Returns
        True when a new Deploy node was created, False when it already existed."""
        if self._db.execute(
            "MATCH (d:Deploy {change_id: $cid}) RETURN count(d) AS n", {"cid": change_id}
        ).fetchone()["n"]:
            return False
        self._db.execute(
            """
            MERGE (d:Deploy {change_id: $cid})
            SET d.ts = $ts, d.author = $author, d.change_type = $ctype,
                d.description = $desc, d.risk = $risk
            WITH d MATCH (s:Service {name: $svc})
            MERGE (d)-[:SHIPPED]->(s)
            """,
            {"cid": change_id, "ts": ts, "svc": service, "author": author,
             "ctype": change_type, "desc": description, "risk": risk},
        )
        self._commit()
        return True

    def list_webhook_incidents(self, limit: int = 20) -> list[dict]:
        return list(self._db.execute(
            "MATCH (i:Incident) WHERE i.source IS NOT NULL "
            "RETURN i.incident_id AS incident_id, i.onset_ts AS onset_ts, "
            "i.source AS source, i.title AS title, i.severity AS severity "
            "ORDER BY i.onset_ts DESC LIMIT $lim",
            {"lim": int(limit)},
        ))

    # ------------------------------------------------------------------ #
    # AUDIT TRAIL: every agent run is written back into the SAME store    #
    # (:Run)-[:RUN_OF]->(:Incident), (:TraceStep)-[:STEP_IN]->(:Run),     #
    # plus evidence edges to the alerts/logs/deploys it used.             #
    # ------------------------------------------------------------------ #
    def record_run(
        self,
        run_id: str,
        incident_id: str,
        brain: str,
        verdict: dict,
        steps: list[dict],
        elapsed_s: float,
        trigger: str = "manual",
        evidence: Optional[dict] = None,
    ) -> None:
        """Persist one agent run: the Run node, its TraceStep nodes, blame and
        evidence edges. Inspectable with plain Cypher, e.g.
        MATCH (t:TraceStep)-[:STEP_IN]->(r:Run {run_id: $id}) RETURN t.node, t.message"""
        evidence = evidence or {}
        self._db.execute(
            """
            MERGE (r:Run {run_id: $rid})
            SET r.incident_id = $iid, r.brain = $brain, r.ts = $now,
                r.elapsed_s = $elapsed, r.trigger = $trigger,
                r.verdict_service = $svc, r.verdict_change_id = $chg,
                r.verdict_change_type = $ctype, r.confidence = $conf,
                r.reasoning = $reason, r.evidence_path = $path,
                r.mode = $mode
            WITH r MATCH (i:Incident {incident_id: $iid})
            MERGE (r)-[:RUN_OF]->(i)
            """,
            {"rid": run_id, "iid": incident_id, "brain": brain, "now": now_iso(),
             "elapsed": round(float(elapsed_s), 3), "trigger": trigger,
             "svc": verdict.get("root_cause_service", ""),
             "chg": verdict.get("change_id", ""),
             "ctype": verdict.get("change_type", ""),
             "conf": float(verdict.get("confidence", 0.0) or 0.0),
             "reason": verdict.get("reasoning", ""),
             "path": verdict.get("evidence_path", []),
             "mode": verdict.get("mode", brain)},
        )
        for idx, step in enumerate(steps):
            self._db.execute(
                """
                MATCH (r:Run {run_id: $rid})
                CREATE (t:TraceStep {run_id: $rid, idx: $idx, node: $node,
                        message: $msg, ts: $now,
                        detail_json: $detail, tool_calls_json: $tools})
                MERGE (t)-[:STEP_IN]->(r)
                """,
                {"rid": run_id, "idx": idx, "node": step.get("node", "?"),
                 "msg": step.get("message", ""), "now": now_iso(),
                 "detail": json.dumps(step.get("detail") or {}, default=str),
                 "tools": json.dumps(step.get("tool_calls") or [], default=str)},
            )
        blamed = verdict.get("root_cause_service", "")
        if blamed:
            self._db.execute(
                """
                MATCH (r:Run {run_id: $rid})
                MATCH (s:Service {name: $svc})
                MERGE (r)-[:BLAMED]->(s)
                """,
                {"rid": run_id, "svc": blamed},
            )
        for name in verdict.get("evidence_path", []):
            self._db.execute(
                """
                MATCH (r:Run {run_id: $rid})
                MATCH (s:Service {name: $name})
                MERGE (r)-[:ON_PATH]->(s)
                """,
                {"rid": run_id, "name": name},
            )
        for aid in evidence.get("alert_ids", []):
            self._db.execute(
                "MATCH (r:Run {run_id: $rid}) MATCH (a:Alert {alert_id: $aid}) "
                "MERGE (r)-[:EVIDENCE_ALERT]->(a)",
                {"rid": run_id, "aid": aid},
            )
        for lid in evidence.get("log_ids", []):
            self._db.execute(
                "MATCH (r:Run {run_id: $rid}) MATCH (l:LogLine {log_id: $lid}) "
                "MERGE (r)-[:EVIDENCE_LOG]->(l)",
                {"rid": run_id, "lid": lid},
            )
        for cid in evidence.get("deploy_ids", []):
            self._db.execute(
                "MATCH (r:Run {run_id: $rid}) MATCH (d:Deploy {change_id: $cid}) "
                "MERGE (r)-[:EVIDENCE_DEPLOY]->(d)",
                {"rid": run_id, "cid": cid},
            )
        self._db.execute(
            """
            MATCH (r:Run {run_id: $rid})
            MATCH (c:Case {incident_id: $iid})
            MERGE (r)-[:WROTE_CASE]->(c)
            """,
            {"rid": run_id, "iid": incident_id},
        )
        self._commit()

    def list_runs(self, limit: int = 30, incident_id: Optional[str] = None) -> list[dict]:
        cypher = (
            "MATCH (r:Run) WHERE 1 = 1"
            + (" AND r.incident_id = $iid" if incident_id else "")
            + (" RETURN r.run_id AS run_id, r.incident_id AS incident_id, r.brain AS brain, "
               "r.ts AS ts, r.trigger AS trigger, r.verdict_service AS verdict_service, "
               "r.verdict_change_id AS verdict_change_id, r.confidence AS confidence, "
               "r.elapsed_s AS elapsed_s ORDER BY r.ts DESC LIMIT $lim")
        )
        params: dict = {"lim": int(limit)}
        if incident_id:
            params["iid"] = incident_id
        return list(self._db.execute(cypher, params))

    def get_run_steps(self, run_id: str) -> list[dict]:
        # materialize plain dicts first: relate Row objects are quirky mappings
        # and in-place mutation does not reliably stick
        out = [dict(r) for r in self._db.execute(
            "MATCH (t:TraceStep {run_id: $rid}) "
            "RETURN t.idx AS idx, t.node AS node, t.message AS message, "
            "t.ts AS ts, t.detail_json AS detail_json, t.tool_calls_json AS tool_calls_json "
            "ORDER BY t.idx",
            {"rid": run_id},
        )]
        for row in out:
            try:
                row["detail"] = json.loads(row.pop("detail_json") or "{}")
            except (TypeError, ValueError):
                row["detail"] = {}
            try:
                row["tool_calls"] = json.loads(row.pop("tool_calls_json") or "[]")
            except (TypeError, ValueError):
                row["tool_calls"] = []
        return out

    def get_run(self, run_id: str) -> Optional[dict]:
        rec = self._db.execute(
            "MATCH (r:Run {run_id: $rid}) RETURN r.run_id AS run_id, "
            "r.incident_id AS incident_id, r.brain AS brain, r.ts AS ts, "
            "r.trigger AS trigger, r.verdict_service AS verdict_service, "
            "r.verdict_change_id AS verdict_change_id, "
            "r.verdict_change_type AS verdict_change_type, "
            "r.confidence AS confidence, r.reasoning AS reasoning, "
            "r.evidence_path AS evidence_path, r.mode AS mode, "
            "r.elapsed_s AS elapsed_s LIMIT 1",
            {"rid": run_id},
        ).fetchone()
        if not rec:
            return None
        run = dict(rec)
        run["steps"] = self.get_run_steps(run_id)
        return run


    # ------------------------------------------------------------------ #
    # Blast radius, human feedback, topology upserts & safe Cypher       #
    # ------------------------------------------------------------------ #
    def blast_radius(self, service: str) -> list[dict]:
        """All upstream services (1..3 hops) that depend on `service`."""
        return list(self._db.execute(
            "MATCH (caller:Service)-[:CALLS*1..3]->(s:Service {name: $name}) "
            "RETURN DISTINCT caller.name AS name, caller.kind AS kind, "
            "caller.team AS team, caller.tier AS tier, "
            "caller.slo_p99_ms AS slo_p99_ms ORDER BY caller.name",
            {"name": service},
        ))

    def upsert_service_edge(
        self,
        from_service: str,
        to_service: str,
        kind: str = "sync",
        criticality: float = 0.7,
    ) -> None:
        """Ensure both Service nodes exist and link (from)-[:CALLS]->(to)."""
        for svc in (from_service, to_service):
            self._db.execute(
                "MERGE (s:Service {name: $name}) "
                "SET s.kind = coalesce(s.kind, 'internal'), "
                "    s.team = coalesce(s.team, 'platform'), "
                "    s.tier = coalesce(s.tier, 'medium'), "
                "    s.slo_p99_ms = coalesce(s.slo_p99_ms, 500)",
                {"name": svc},
            )
        self._db.execute(
            "MATCH (a:Service {name: $from_svc}) "
            "MATCH (b:Service {name: $to_svc}) "
            "MERGE (a)-[c:CALLS]->(b) "
            "SET c.kind = $kind, c.criticality = $crit",
            {"from_svc": from_service, "to_svc": to_service, "kind": kind, "crit": float(criticality)},
        )
        self._commit()

    def record_feedback(
        self,
        incident_id: str,
        confirmed: bool,
        corrected_service: Optional[str] = None,
        note: str = "",
    ) -> dict:
        """Human-in-the-loop verification: confirm or override a Case verdict."""
        if not self.service_exists(corrected_service) if corrected_service else False:
            self.upsert_ingested_service(corrected_service)  # type: ignore[arg-type]

        existing = list(self._db.execute(
            "MATCH (c:Case {incident_id: $iid}) RETURN c.root_cause_service AS svc LIMIT 1",
            {"iid": incident_id},
        ))
        if not existing:
            target = corrected_service or "unknown"
            self.remember_case(
                {
                    "root_cause_service": target,
                    "change_id": "",
                    "change_type": "human_verified",
                    "confidence": 0.99 if confirmed or corrected_service else 0.5,
                    "evidence_path": [target],
                },
                incident_id=incident_id,
                onset_ts=now_iso(),
                brain="human",
            )

        if corrected_service:
            self._db.execute(
                "MATCH (c:Case {incident_id: $iid})-[r:BLAMES]->() DELETE r",
                {"iid": incident_id},
            )
            self._db.execute(
                "MATCH (c:Case {incident_id: $iid}) "
                "MATCH (s:Service {name: $svc}) "
                "SET c.root_cause_service = $svc, c.human_verified = true, "
                "    c.human_corrected = true, c.feedback_note = $note, "
                "    c.confidence = 0.99, c.feedback_ts = $now "
                "MERGE (c)-[:BLAMES]->(s)",
                {"iid": incident_id, "svc": corrected_service, "note": note, "now": now_iso()},
            )
        else:
            self._db.execute(
                "MATCH (c:Case {incident_id: $iid}) "
                "SET c.human_verified = $conf, c.human_corrected = false, "
                "    c.feedback_note = $note, c.feedback_ts = $now, "
                "    c.confidence = CASE WHEN $conf THEN 0.99 ELSE c.confidence END",
                {"iid": incident_id, "conf": bool(confirmed), "note": note, "now": now_iso()},
            )
        self._commit()
        rec = self._db.execute(
            "MATCH (c:Case {incident_id: $iid}) "
            "RETURN c.incident_id AS incident_id, c.root_cause_service AS root_cause_service, "
            "c.human_verified AS human_verified, c.human_corrected AS human_corrected, "
            "c.feedback_note AS feedback_note, c.confidence AS confidence LIMIT 1",
            {"iid": incident_id},
        ).fetchone()
        return dict(rec) if rec else {"incident_id": incident_id, "human_verified": confirmed}

    _WRITE_RE = re.compile(
        r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|CALL\s+dbms)\b",
        re.IGNORECASE,
    )

    def run_readonly_cypher(
        self, query: str, params: Optional[dict] = None, limit: int = 100
    ) -> dict:
        """Execute a read-only Cypher query for the Judge Cypher Explorer & MCP."""
        q = (query or "").strip()
        if not q:
            raise ValueError("Cypher query cannot be empty")
        if self._WRITE_RE.search(q):
            raise ValueError("Read-only Cypher endpoint: write clauses (CREATE/MERGE/DELETE/SET/DROP) are blocked")
        cursor = self._db.execute(q, params or {})
        raw_rows = list(cursor)
        truncated = len(raw_rows) > limit
        rows = [dict(r) for r in raw_rows[:limit]]
        cols = list(rows[0].keys()) if rows else []
        return {"columns": cols, "rows": rows, "count": len(rows), "truncated": truncated}

    def close(self) -> None:
        if not self._db.closed:
            self._db.close()
