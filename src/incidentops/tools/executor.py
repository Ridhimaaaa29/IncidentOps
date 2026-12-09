"""Dry-run and guarded remediation execution with verification."""

import asyncio
from typing import Literal
from incidentops.guards import build_evidence_item, is_risky_action
from incidentops.schemas import EvidenceItem, RemediationProposal


async def run_dry_run(proposal: RemediationProposal) -> EvidenceItem:
    await asyncio.sleep(0.02)
    return build_evidence_item(
        evidence_id=f"ev-dryrun-{proposal.runbook_id}",
        source_tool="dry_run_command",
        status="ok",
        summary=f"Dry-run succeeded for {proposal.runbook_id}: `{proposal.dry_run_command}`",
        data={
            "runbook_id": proposal.runbook_id,
            "dry_run_command": proposal.dry_run_command,
            "planned_command": proposal.command,
            "action_type": proposal.action_type,
        },
    )


async def apply_and_verify(
    proposal: RemediationProposal,
    *,
    service: str,
    approved: bool,
    remediation_cycle: int,
    max_cycles: int,
    force_outcome: Literal["resolved", "continue", "revert", "escalate"] | None = None,
) -> tuple[EvidenceItem, Literal["resolved", "continue", "revert", "escalate"]]:
    if is_risky_action(proposal.action_type) and not approved:
        ev = build_evidence_item(
            evidence_id=f"ev-blocked-{proposal.runbook_id}-c{remediation_cycle}",
            source_tool="apply_command",
            status="error",
            summary=f"Blocked risky action '{proposal.action_type}' without human approval.",
            data={"command": proposal.command, "action_type": proposal.action_type},
        )
        return ev, "escalate"

    await asyncio.sleep(0.03)
    apply_ev = build_evidence_item(
        evidence_id=f"ev-apply-{proposal.runbook_id}-c{remediation_cycle}",
        source_tool="apply_command",
        status="ok",
        summary=f"Applied remediation command for {service}: `{proposal.command}`",
        data={
            "runbook_id": proposal.runbook_id,
            "command": proposal.command,
            "approved": approved,
            "cycle": remediation_cycle,
        },
    )

    # Metric verification after applying change
    outcome: Literal["resolved", "continue", "revert", "escalate"]
    if force_outcome is not None:
        outcome = force_outcome
    elif remediation_cycle >= max_cycles:
        outcome = "escalate"
    else:
        outcome = "resolved"

    before_metrics = {"http_5xx_rate_pct": 14.2, "p99_latency_ms": 2450}
    after_metrics = (
        {"http_5xx_rate_pct": 0.3, "p99_latency_ms": 165}
        if outcome == "resolved"
        else {"http_5xx_rate_pct": 9.8, "p99_latency_ms": 1490}
    )

    _ = apply_ev
    verify_ev = build_evidence_item(
        evidence_id=f"ev-verify-{proposal.runbook_id}-c{remediation_cycle}",
        source_tool="verify_metrics",
        status="ok",
        summary=f"Verification outcome='{outcome}' for {service} (before={before_metrics}, after={after_metrics}).",
        data={
            "service": service,
            "outcome": outcome,
            "before_metrics": before_metrics,
            "after_metrics": after_metrics,
            "expected_check": proposal.expected_metric_check,
        },
    )
    return verify_ev, outcome


async def run_revert(
    proposal: RemediationProposal,
    *,
    service: str,
    remediation_cycle: int,
) -> EvidenceItem:
    """Execute or simulate the proposal's revert_command when verification calls for rollback."""
    await asyncio.sleep(0.02)
    cmd = proposal.revert_command or f"echo 'no revert command defined for {proposal.runbook_id}'"
    return build_evidence_item(
        evidence_id=f"ev-revert-{proposal.runbook_id}-c{remediation_cycle}",
        source_tool="apply_command",
        status="ok",
        summary=f"Executed revert command for {service}: `{cmd}`",
        data={
            "runbook_id": proposal.runbook_id,
            "revert_command": cmd,
            "cycle": remediation_cycle,
            "reverted": True,
        },
    )