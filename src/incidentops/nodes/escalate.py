"""Human escalation node with an evidence pack."""

from typing import Any
from incidentops.guards import make_audit_entry
from incidentops.state import IncidentState


async def escalate_node(state: IncidentState) -> dict[str, Any]:
    pack = {
        "incident_thread_id": state["incident_thread_id"],
        "service": state["affected_service"],
        "severity": state["severity"],
        "assigned_engineer": state.get("assigned_engineer", "oncall-primary"),
        "guard_tripped_reason": state.get("guard_tripped_reason"),
        "remediation_cycle": state.get("remediation_cycle", 0),
        "remediation_outcome": state.get("remediation_outcome", "escalate"),
        "hypotheses": [h.model_dump() for h in state.get("hypotheses", [])],
        "evidence_count": len(state.get("evidence_log", [])),
    }

    audit = make_audit_entry(
        node="escalate",
        actor="fixed_code",
        action="escalated_with_evidence_pack",
        details=pack,
    )

    return {
        "escalated": True,
        "escalation_pack": pack,
        "remediation_outcome": "escalate",
        "audit_trail": [audit],
    }