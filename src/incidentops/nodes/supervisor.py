"""Typed worker-routing node with repeat-route protection."""

from typing import Any
from incidentops.guards import apply_repeat_route_guard, make_audit_entry
from incidentops.llm import invoke_structured
from incidentops.schemas import SupervisorRoute
from incidentops.state import IncidentState


def _fallback_route(state: IncidentState) -> SupervisorRoute:
    evidence_count = len(state.get("evidence_log", []))
    hypotheses = state.get("hypotheses", [])
    outcome = state.get("remediation_outcome", "pending")
    cycle = state.get("remediation_cycle", 0)
    max_cycles = state.get("max_cycles", 3)

    if outcome == "resolved":
        return SupervisorRoute(
            next_worker="postmortem",
            reason="Incident verified as resolved; generating postmortem draft from audit trail.",
        )
    if outcome == "escalate" or cycle >= max_cycles:
        return SupervisorRoute(
            next_worker="escalate",
            reason="Remediation escalated or max cycles reached; notifying human with evidence pack.",
        )
    if evidence_count == 0:
        return SupervisorRoute(
            next_worker="parallel_diagnosis",
            reason="No diagnostic evidence gathered yet; running logs, metrics, and changes in parallel.",
        )
    if not hypotheses:
        return SupervisorRoute(
            next_worker="hypothesis_ranker",
            reason="Diagnostic evidence available; ranking candidate root-cause hypotheses.",
        )
    return SupervisorRoute(
        next_worker="remediation",
        reason="Hypotheses ranked; proposing and dry-running runbook-guided remediation.",
    )


async def supervisor_node(state: IncidentState) -> dict[str, Any]:
    proposed = await invoke_structured(
        SupervisorRoute,
        system_prompt=(
            "You are the IncidentOps Supervisor. Choose exactly one next_worker from: "
            "['parallel_diagnosis', 'hypothesis_ranker', 'remediation', 'postmortem', 'escalate']. "
            "Follow this order unless state dictates otherwise: "
            "parallel_diagnosis -> hypothesis_ranker -> remediation -> postmortem (or escalate)."
        ),
        user_prompt=(
            f"Service={state.get('affected_service')}, Severity={state.get('severity')}, "
            f"EvidenceCount={len(state.get('evidence_log', []))}, "
            f"HypothesesCount={len(state.get('hypotheses', []))}, "
            f"RemediationCycle={state.get('remediation_cycle', 0)}/{state.get('max_cycles', 3)}, "
            f"LastOutcome={state.get('remediation_outcome', 'pending')}, "
            f"RouteHistory={state.get('route_history', [])}"
        ),
        fallback_factory=lambda: _fallback_route(state),
    )

    guarded_route, guard_reason = apply_repeat_route_guard(
        proposed_route=proposed,
        route_history=state.get("route_history", []),
        has_hypotheses=bool(state.get("hypotheses")),
        remediation_cycle=state.get("remediation_cycle", 0),
        max_cycles=state.get("max_cycles", 3),
    )

    audit = make_audit_entry(
        node="supervisor",
        actor="fixed_code" if guard_reason else "model",
        action="routed_worker",
        details={
            "proposed_worker": proposed.next_worker,
            "effective_worker": guarded_route.next_worker,
            "reason": guarded_route.reason,
            "guard_tripped": guard_reason,
        },
    )

    return {
        "current_route": guarded_route,
        "route_history": [guarded_route.next_worker],
        "guard_tripped_reason": guard_reason,
        "audit_trail": [audit],
    }