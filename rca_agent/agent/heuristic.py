"""Deterministic heuristic brain.

It runs the *same steps* as the LLM brain, just without language models:

  triage -> localize -> correlate -> verify (+ memory) -> report

Used for (a) zero-cost dry-runs with no API key, (b) pytest of the whole
pipeline, (c) graceful fallback whenever an LLM reply fails to parse.

The verify step consults the agent's own memory (Case nodes in the same
Relate store): a service the agent blamed in earlier incidents gets a
precedent bonus. That is the "memory makes the agent better" mechanism.
"""

from __future__ import annotations

from rca_agent.schema import RCAResult
from rca_agent.store.graph import RelateGraph
from rca_agent.utils import shift

SEVERITY_WEIGHT = {"critical": 4.0, "high": 3.0, "medium": 2.0, "low": 1.0}

CHANGE_TYPE_WEIGHT = {
    "config_change": 3.0,
    "migration": 3.0,
    "dependency_upgrade": 2.5,
    "infra_change": 2.2,
    "code_release": 2.0,
}


def heuristic_triage(alerts: list[dict]) -> dict:
    score: dict[str, float] = {}
    severity_seen = []
    for a in alerts:
        score[a["service"]] = score.get(a["service"], 0.0) + SEVERITY_WEIGHT.get(a["severity"], 1.0)
        severity_seen.append(a["severity"])
    if not score:
        return {"primary_symptom_service": "", "loud_services": [], "severity": "SEV3", "summary": "no alerts"}
    ranked = sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))
    primary, top_score = ranked[0]
    loud = [name for name, s in ranked if s >= max(3.0, top_score * 0.5)]
    sev = "SEV1" if "critical" in severity_seen else ("SEV2" if "high" in severity_seen else "SEV3")
    return {
        "primary_symptom_service": primary,
        "loud_services": loud,
        "severity": sev,
        "summary": f"{primary} is the loudest alerting service ({int(top_score)} severity points)",
    }


def heuristic_localize(db: RelateGraph, triage: dict) -> list[dict]:
    primary = triage.get("primary_symptom_service", "")
    loud = triage.get("loud_services") or ([primary] if primary else [])
    candidates: dict[str, str] = {}
    if primary:
        candidates[primary] = "primary symptom service - alerts land here"
    for svc in loud:
        for dep in db.downstream(svc):
            tag = "shared infra hit by several loud services" if len(loud) > 1 else f"direct dependency of {svc}"
            candidates.setdefault(
                dep["name"], f"downstream dependency of {svc} ({tag})"
            )
        for dep2 in [d for d in db.downstream(svc) if d["kind"] == "internal"]:
            for dep3 in db.downstream(dep2["name"]):
                candidates.setdefault(dep3["name"], f"2 hops downstream of {svc} via {dep2['name']}")
    for shared in db.shared_dependencies(loud):
        candidates.setdefault(
            shared["name"],
            f"shared dependency reached by {shared['users']} of the loud services",
        )
    ordered = [{"service": k, "reason": v} for k, v in candidates.items() if k]
    internal_first = [c for c in ordered if (db.get_service(c["service"]) or {}).get("kind") != "external"]
    external = [c for c in ordered if c not in internal_first]
    return (internal_first + external)[:12]


def heuristic_correlate(db: RelateGraph, onset_ts: str, candidates: list[dict]) -> list[dict]:
    start = shift(onset_ts, -90)
    end = shift(onset_ts, 10)
    hypotheses: list[dict] = []
    for cand in candidates:
        svc = cand["service"]
        for d in db.get_deploys(start, end, service=svc):
            w = CHANGE_TYPE_WEIGHT.get(d["change_type"], 1.5)
            plaus = w / 3.0
            hypotheses.append({
                "service": svc,
                "change_id": d["change_id"],
                "change_type": d["change_type"],
                "description": d["description"],
                "ts": d["ts"],
                "plausibility": round(min(plaus, 0.99), 2),
            })
    hypotheses.sort(key=lambda h: -h["plausibility"])
    return hypotheses


def heuristic_verify(
    db: RelateGraph,
    incident_id: str,
    triage: dict,
    hypotheses: list[dict],
) -> RCAResult:
    primary = triage.get("primary_symptom_service", "")
    loud = triage.get("loud_services", [])
    augmented = list(hypotheses)
    seen_services = {h["service"] for h in augmented}

    # Include downstream candidates that have ERROR logs in THIS incident (latent
    # regression). Do NOT inject candidates just because a past verified case exists
    # for the service: that causes cross-incident memory to fabricate hypotheses and
    # override the graph-walk signal.
    for cand in heuristic_localize(db, triage):
        svc = cand["service"]
        if svc in seen_services:
            continue
        if db.error_log_count(incident_id, svc) > 0:
            augmented.append({
                "service": svc,
                "change_id": "",
                "change_type": "latent_regression",
                "description": "no recent deploy in window; error logs present during incident window",
                "ts": "",
                "plausibility": 0.25,
            })
            seen_services.add(svc)

    best, best_score = None, -1.0
    best_precedents: list[dict] = []
    for h in augmented:
        score = h["plausibility"]
        err_count = db.error_log_count(incident_id, h["service"])
        err_bonus = min(err_count, 3) * 0.15
        score += err_bonus
        if h["service"] == primary and primary in loud:
            score -= 0.6  # the loudest service is usually a victim, not the cause
        if (db.get_service(h["service"]) or {}).get("kind") == "external" and h["service"] not in loud:
            score += 0.5  # quiet shared infra that several victims hit: prime suspect
        # ---- memory: precedent bonus from trusted (human-verified) cases ---- #
        # Only human-verified cases influence scoring. This prevents unverified /
        # wrong agent self-diagnoses from poisoning later incidents (warm >= cold).
        # Guard against cross-incident contamination: only let memory reinforce a
        # hypothesis that already has current-incident evidence (a deploy in the
        # window, or error logs, or the service is itself the loud/primary symptom).
        # Memory should tilt close calls, not override the graph walk.
        has_current_evidence = bool(h.get("change_id")) or err_count > 0 or h["service"] in loud
        precedents: list[dict] = []
        if has_current_evidence:
            precedents = db.recall_cases(
                service=h["service"], exclude_incident=incident_id, limit=3, verified_only=True
            )
            # Prefer precedents whose change type matches the current hypothesis.
            matching = [p for p in precedents if p.get("change_type") == h.get("change_type")]
            support = matching if matching else precedents
            trust = sum(0.2 for _ in support)
            score += min(trust, 0.4)
        if score > best_score:
            best, best_score = h, score
            best_precedents = precedents
    if best is None:
        return RCAResult(root_cause_service=primary, reasoning="no deploy hypotheses found", mode="heuristic")
    path = db.find_path(primary, best["service"]) or (
        [primary, best["service"]] if primary != best["service"] else [primary]
    )
    key_lines = [
        row["message"]
        for row in db.search_logs(incident_id, service=best["service"], level="ERROR", limit=3)
    ]
    blast = [u["name"] for u in db.blast_radius(best["service"])]
    svc_info = db.get_service(best["service"]) or {}
    team = svc_info.get("team", "on-call")
    if best["change_id"]:
        remediation = (
            f"Roll back {best['change_id']} ({best['change_type']}) on {best['service']} "
            f"and notify {team} on-call; monitor {len(blast)} upstream dependent(s)."
        )
        lead = (
            f"{best['service']} shipped {best['change_id']} ({best['change_type']}: "
            f"{best['description']}) inside the incident window"
        )
    else:
        remediation = (
            f"Restart/drain unhealthy instances of {best['service']} ({team} on-call) "
            f"and inspect latent regression logs; {len(blast)} upstream service(s) impacted."
        )
        lead = f"{best['service']} had no deploy in the window (latent regression)"
    memory_note = ""
    if best_precedents:
        ids = ", ".join(p["incident_id"] for p in best_precedents[:2])
        memory_note = (
            f" Memory precedent: verified case(s) {ids} previously blamed this same service "
            f"and had matching current-incident evidence, so recall modestly raised its score."
        )
    return RCAResult(
        root_cause_service=best["service"],
        change_id=best["change_id"],
        change_type=best["change_type"],
        confidence=round(min(best_score / 3.0, 0.95), 2),
        evidence_path=path,
        key_log_lines=key_lines,
        blast_radius=blast,
        remediation=remediation,
        reasoning=(
            f"{lead}; it shows {len(key_lines)} error "
            f"log lines during the incident; propagation path from the loudest victim: "
            f"{' -> '.join(path)}.{memory_note}"
        ),
        mode="heuristic",
    )
