"""Runbook-guided, risk-checked remediation and approval node."""

from typing import Any
from langgraph.types import interrupt
from incidentops.guards import is_risky_action, make_audit_entry
from incidentops.rag.milvus_store import RunbookStore
from incidentops.schemas import ApprovalDecision, RemediationProposal
from incidentops.state import IncidentState
from incidentops.tools.executor import apply_and_verify, run_dry_run, run_revert

_store: RunbookStore | None = None


def _get_store() -> RunbookStore:
    global _store
    if _store is None:
        _store = RunbookStore()
    return _store


def _build_proposal(state: IncidentState, runbook_hits: list[dict[str, Any]]) -> RemediationProposal:
    service = state["affected_service"]
    top_hyp = state["hypotheses"][0] if state.get("hypotheses") else None
    hyp_id = top_hyp.hypothesis_id if top_hyp else "H-1"
    cause_text = (top_hyp.root_cause if top_hyp else service).lower()

    top_rb = runbook_hits[0] if runbook_hits else {}
    rb_id = top_rb.get("runbook_id", "RB-GEN-001")

    if "gateway" in service or "502" in cause_text or "canary" in cause_text:
        return RemediationProposal(
            runbook_id=rb_id,
            target_hypothesis_id=hyp_id,
            action_type="rollback",
            command=f"kubectl rollout undo deployment/{service} -n prod",
            dry_run_command=f"kubectl rollout undo deployment/{service} -n prod --dry-run=client",
            revert_command=f"kubectl rollout history deployment/{service} -n prod",
            expected_metric_check="5xx/502 error rate drops below 1% and p99 latency normalizes",
            rationale=f"Matched runbook {rb_id} for hypothesis {hyp_id}.",
        )

    return RemediationProposal(
        runbook_id=rb_id,
        target_hypothesis_id=hyp_id,
        action_type="restart",
        command=f"kubectl rollout restart deployment/{service} -n prod",
        dry_run_command=f"kubectl rollout restart deployment/{service} -n prod --dry-run=client",
        revert_command=f"kubectl rollout undo deployment/{service} -n prod",
        expected_metric_check="DB pool contention clears and 5xx rate drops below 1%",
        rationale=f"Matched runbook {rb_id} for hypothesis {hyp_id}.",
    )


async def remediation_node(state: IncidentState) -> dict[str, Any]:
    cycle = state.get("remediation_cycle", 0) + 1
    max_cycles = state.get("max_cycles", 3)
    service = state["affected_service"]

    if cycle > max_cycles:
        audit = make_audit_entry(
            node="remediation",
            actor="fixed_code",
            action="max_cycles_reached",
            details={"cycle": cycle, "max_cycles": max_cycles},
        )
        return {
            "remediation_cycle": cycle,
            "remediation_outcome": "escalate",
            "audit_trail": [audit],
        }

    top_cause = state["hypotheses"][0].root_cause if state.get("hypotheses") else service
    hits = _get_store().search(query=top_cause, service=service, top_k=2)
    proposal = _build_proposal(state, hits)

    # 1. Dry-run first
    dry_ev = await run_dry_run(proposal)

    # 2. Risk check in fixed code
    risky = is_risky_action(proposal.action_type)
    approved = True
    decision_obj: ApprovalDecision | None = None
    extra_audits = [
        make_audit_entry(
            node="remediation",
            actor="model",
            action="proposed_and_dry_ran",
            details={
                "cycle": cycle,
                "proposal": proposal.model_dump(),
                "dry_run_evidence_id": dry_ev.evidence_id,
                "is_risky": risky,
            },
        )
    ]

    # 3. True LangGraph interrupt() for risky actions
    if risky:
        evidence_pack = {
            "incident_thread_id": state["incident_thread_id"],
            "service": service,
            "severity": state["severity"],
            "hypotheses": [h.model_dump() for h in state.get("hypotheses", [])],
            "dry_run": dry_ev.model_dump(),
            "planned_command": proposal.command,
            "action_type": proposal.action_type,
        }
        resume_payload = interrupt(evidence_pack)
        if isinstance(resume_payload, dict):
            decision_obj = ApprovalDecision.model_validate(resume_payload)
        elif isinstance(resume_payload, ApprovalDecision):
            decision_obj = resume_payload
        else:
            decision_obj = ApprovalDecision(decision="rejected", comment="Invalid interrupt response")

        extra_audits.append(
            make_audit_entry(
                node="remediation",
                actor="human",
                action=f"approval_{decision_obj.decision}",
                details=decision_obj.model_dump(),
            )
        )

        if decision_obj.decision != "approved":
            outcome = "escalate" if decision_obj.decision == "timeout" else "continue"
            return {
                "evidence_log": [dry_ev],
                "remediation_cycle": cycle,
                "current_proposal": proposal,
                "dry_run_passed": True,
                "is_risky_action": risky,
                "approval_decision": decision_obj,
                "remediation_outcome": outcome,
                "audit_trail": extra_audits,
            }
        approved = True

    # 4. Apply & verify against metrics
    force_outcome = state.get("alert_payload", {}).get("simulate_remediation_outcome")
    verify_ev, outcome = await apply_and_verify(
        proposal,
        service=service,
        approved=approved,
        remediation_cycle=cycle,
        max_cycles=max_cycles,
        force_outcome=force_outcome,
    )

    evidence_items = [dry_ev, verify_ev]
    extra_audits.append(
        make_audit_entry(
            node="remediation",
            actor="fixed_code",
            action="applied_and_verified",
            details={"cycle": cycle, "outcome": outcome, "verify_evidence_id": verify_ev.evidence_id},
        )
    )

    # Execute and audit the revert command before returning to supervisor
    if outcome == "revert":
        revert_ev = await run_revert(proposal, service=service, remediation_cycle=cycle)
        evidence_items.append(revert_ev)
        extra_audits.append(
            make_audit_entry(
                node="remediation",
                actor="fixed_code",
                action="executed_revert",
                details={
                    "cycle": cycle,
                    "revert_command": proposal.revert_command,
                    "revert_evidence_id": revert_ev.evidence_id,
                },
            )
        )

    return {
        "evidence_log": evidence_items,
        "remediation_cycle": cycle,
        "current_proposal": proposal,
        "dry_run_passed": True,
        "is_risky_action": risky,
        "approval_decision": decision_obj,
        "remediation_outcome": outcome,
        "audit_trail": extra_audits,
    }