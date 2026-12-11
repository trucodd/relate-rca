"""Postmortem renderer - used by the heuristic brain and as LLM fallback."""

from __future__ import annotations

from rca_agent.utils import parse_ts

RECOMMENDATIONS = {
    "config_change": [
        "Roll back change {chg} and restore the previous configuration",
        "Add a config-validation gate to the CD pipeline (schema + range checks)",
        "Canary config changes on a single instance before full rollout",
    ],
    "dependency_upgrade": [
        "Roll back change {chg} and pin the previous library version",
        "Add a load-test stage that runs 30 minutes before dependency upgrades ship",
        "Alert on heap/fd growth rates for 12h after every upgrade",
    ],
    "code_release": [
        "Roll back release {chg} via the standard revert path",
        "Expand canary analysis window from 5 to 30 minutes for tier-critical services",
        "Add a regression test for the failing code path found in the logs",
    ],
    "migration": [
        "Roll back migration {chg} and restore the pre-migration schema",
        "Require EXPLAIN plans and new indexes as part of every migration review",
        "Alert on lock wait time and query duration regression for migrated tables",
    ],
    "infra_change": [
        "Revert resource limits applied in {chg} and right-size via load tests",
        "Alert on cgroup CPU throttling and container restarts (OOMKilled)",
        "Require a staged rollout for infra changes touching shared components",
    ],
}


def render_postmortem(result: dict, triage: dict, incident_id: str, onset_ts: str) -> str:
    path = result.get("evidence_path") or []
    path_md = " -> ".join(path) if path else "_path unavailable_"
    lines = result.get("key_log_lines") or []
    recs = RECOMMENDATIONS.get(result.get("change_type", ""), RECOMMENDATIONS["code_release"])
    recs = [r.format(chg=result.get("change_id", "N/A")) for r in recs]
    impact = ", ".join(triage.get("loud_services", [])) or triage.get("primary_symptom_service", "N/A")
    change_desc = result.get("reasoning", "")
    words = f"**Incident {incident_id}** (onset {onset_ts})"

    md = f"""# Postmortem: {incident_id}

{words}

## Summary
{result.get('reasoning', change_desc)}

## Impact
Degradation observed on: {impact}. Severity: {triage.get('severity', 'SEV2')}.
- **Blast radius**: {', '.join(result.get('blast_radius') or []) or 'isolated'}

## Root Cause
- **Service**: `{result.get('root_cause_service', 'unknown')}`
- **Change**: `{result.get('change_id', 'N/A')}` ({result.get('change_type', 'unknown')})
- **Confidence**: {result.get('confidence', 0):.0%}

## Evidence
- **Propagation path** (each arrow = "depends on"): `{path_md}`
- **Key log lines** from the root-cause service:
"""
    for line in lines:
        md += f"  - `{line}`\n"
    remediation = result.get("remediation") or "Investigate root service and roll back recent changes."
    md += f"""
## Immediate Remediation
{remediation}

## Recommendations
"""
    for r in recs:
        md += f"- {r}\n"
    return md
