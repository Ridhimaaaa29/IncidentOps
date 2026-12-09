"""Incident severity and affected-service classification node."""

from typing import Any
from incidentops.guards import make_audit_entry
from incidentops.llm import invoke_structured
from incidentops.schemas import TriageResult
from incidentops.state import IncidentState


def _fallback_triage(alert: dict[str, Any]) -> TriageResult:
    service = str(alert.get("service") or "checkout-service")
    raw_sev = str(alert.get("severity") or "P2").upper()
    sev = raw_sev if raw_sev in {"P1", "P2", "P3", "P4"} else "P2"
    summary = str(alert.get("message") or f"Alert triggered on {service}")
    return TriageResult(severity=sev, affected_service=service, summary=summary)  # type: ignore[arg-type]


async def triage_node(state: IncidentState) -> dict[str, Any]:
    alert = state["alert_payload"]
    result = await invoke_structured(
        TriageResult,
        system_prompt=(
            "You are an incident triage agent. Classify alert severity (P1-P4) and identify "
            "the affected service accurately from the alert payload."
        ),
        user_prompt=f"Alert payload: {alert}",
        fallback_factory=lambda: _fallback_triage(alert),
    )

    audit = make_audit_entry(
        node="triage",
        actor="model",
        action="classified_alert",
        details={
            "severity": result.severity,
            "affected_service": result.affected_service,
            "summary": result.summary,
        },
    )
    return {
        "severity": result.severity,
        "affected_service": result.affected_service,
        "audit_trail": [audit],
    }