"""LangGraph incident state and reducer definitions."""

import operator
from typing import Annotated, Any, Literal, TypedDict
from incidentops.schemas import (
    ApprovalDecision,
    AuditEntry,
    EvidenceItem,
    Hypothesis,
    RemediationProposal,
    SupervisorRoute,
)


class IncidentState(TypedDict):
    # Thread & Alert Identity (Rule 7)
    incident_thread_id: str
    alert_payload: dict[str, Any]
    started_at_iso: str

    # Triage
    severity: Literal["P1", "P2", "P3", "P4"]
    affected_service: str

    # Supervisor Routing & Repeat-Route Guard (Rule 1)
    current_route: SupervisorRoute | None
    route_history: Annotated[list[str], operator.add]
    guard_tripped_reason: str | None

    # Diagnosis & Join SLA (Rules 2, 6, 10)
    evidence_log: Annotated[list[EvidenceItem], operator.add]
    diagnosis_join_status: Literal[
    "pending",
    "complete",
    "partial_timeout",
    "partial_failure",
]
    first_hypothesis_elapsed_s: float | None
    first_hypothesis_sla_met: bool | None
    hypotheses: list[Hypothesis]

    # Remediation Loop & Approval Gate (Rules 3, 4, 5)
    remediation_cycle: int
    max_cycles: int
    current_proposal: RemediationProposal | None
    dry_run_passed: bool
    is_risky_action: bool
    approval_decision: ApprovalDecision | None
    remediation_outcome: Literal[
        "pending",
        "resolved",
        "continue",
        "revert",
        "escalate",
    ]

    # Escalation, Handover & Postmortem (Rules 7, 8, 9)
    escalated: bool
    escalation_pack: dict[str, Any] | None
    assigned_engineer: str
    postmortem_draft: str | None
    requires_postmortem_review: bool

    # Complete Append-Only Audit Trail
    audit_trail: Annotated[list[AuditEntry], operator.add]