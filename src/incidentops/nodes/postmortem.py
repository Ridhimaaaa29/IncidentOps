"""Audit-backed postmortem drafting node for human review."""

from typing import Any
from incidentops.guards import make_audit_entry
from incidentops.llm import invoke_text
from incidentops.state import IncidentState


def _fallback_postmortem(state: IncidentState) -> str:
    thread_id = state.get("incident_thread_id", "UNKNOWN")
    service = state.get("affected_service", "unknown-service")
    severity = state.get("severity", "P2")
    engineer = state.get("assigned_engineer", "oncall-primary")
    outcome = state.get("remediation_outcome", "pending")
    escalated = state.get("escalated", False)
    sla_met = state.get("first_hypothesis_sla_met")
    elapsed = state.get("first_hypothesis_elapsed_s")

    hypotheses = state.get("hypotheses", [])
    top_hyp = hypotheses[0] if hypotheses else None
    hyp_line = (
        f"{top_hyp.root_cause} (confidence={top_hyp.confidence:.2f})"
        if top_hyp
        else "No high-confidence hypothesis confirmed."
    )

    proposal = state.get("current_proposal")
    rem_line = (
        f"`{proposal.command}` (action={proposal.action_type}, runbook={proposal.runbook_id})"
        if proposal
        else "No remediation command executed."
    )

    approval = state.get("approval_decision")
    approval_line = (
        f"{approval.decision} by {approval.approver}"
        + (f" ({approval.comment})" if approval.comment else "")
        if approval
        else "Not required / not recorded"
    )

    timeline_lines = []
    for entry in state.get("audit_trail", []):
        ts = entry.timestamp.strftime("%H:%M:%S UTC")
        timeline_lines.append(f"- `{ts}` **[{entry.node} / {entry.actor}]** {entry.action}")

    timeline_block = "\n".join(timeline_lines) if timeline_lines else "- No audit entries recorded."

    return "\n".join(
        [
            f"# Postmortem Draft: {thread_id} ({service})",
            "",
            f"- **Severity:** {severity}",
            f"- **Assigned Engineer:** {engineer}",
            f"- **Final Outcome:** {outcome} (escalated={escalated})",
            f"- **First Hypothesis SLA (<=120s):** met={sla_met} ({elapsed}s)",
            "",
            "## Root Cause Summary",
            hyp_line,
            "",
            "## Remediation & Approval",
            f"- **Planned/Applied Action:** {rem_line}",
            f"- **Human Approval:** {approval_line}",
            f"- **Cycles Used:** {state.get('remediation_cycle', 0)} / {state.get('max_cycles', 3)}",
            "",
            "## Audit Timeline",
            timeline_block,
            "",
            "> **Status:** Draft — Requires Human Review before publishing.",
        ]
    )


async def postmortem_node(state: IncidentState) -> dict[str, Any]:
    fallback = _fallback_postmortem(state)
    audit_summary = [
        {
            "ts": e.timestamp.isoformat(),
            "node": e.node,
            "actor": e.actor,
            "action": e.action,
        }
        for e in state.get("audit_trail", [])
    ]

    draft = await invoke_text(
        system_prompt=(
            "You are an IncidentOps Postmortem writer. Produce a concise, factual Markdown "
            "postmortem draft grounded strictly in the provided incident state and audit trail. "
            "Mark it clearly as a draft requiring human review."
        ),
        user_prompt=(
            f"Thread={state.get('incident_thread_id')}, Service={state.get('affected_service')}, "
            f"Severity={state.get('severity')}, Outcome={state.get('remediation_outcome')}, "
            f"Escalated={state.get('escalated')}, AuditTrail={audit_summary}"
        ),
        fallback_text=fallback,
    )

    audit = make_audit_entry(
        node="postmortem",
        actor="model",
        action="drafted_postmortem",
        details={"requires_review": True, "draft_length": len(draft)},
    )

    return {
        "postmortem_draft": draft,
        "requires_postmortem_review": True,
        "audit_trail": [audit],
    }
