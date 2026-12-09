"""Typed Pydantic contracts shared by the incident workflow."""

from datetime import datetime, timezone
from typing import Any, Literal
from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


# 1. Single Typed Supervisor Route (Rule 1)
WorkerTarget = Literal[
    "parallel_diagnosis",
    "hypothesis_ranker",
    "remediation",
    "postmortem",
    "escalate",
]


class SupervisorRoute(BaseModel):
    next_worker: WorkerTarget = Field(
        description="Next node to execute in the IncidentOps graph."
    )
    reason: str = Field(
        min_length=5,
        description="Concise justification grounded in current incident state.",
    )


# 2. Triage Output
class TriageResult(BaseModel):
    severity: Literal["P1", "P2", "P3", "P4"]
    affected_service: str
    summary: str


# 3. Evidence with Strict Provenance (Requirement 5 & Rule 10)
class EvidenceItem(BaseModel):
    evidence_id: str
    source_tool: Literal[
        "fetch_logs",
        "fetch_metrics",
        "fetch_recent_changes",
        "search_runbooks",
        "dry_run_command",
        "apply_command",
        "verify_metrics",
    ]
    timestamp: datetime = Field(default_factory=utc_now)
    status: Literal["ok", "timeout", "error", "truncated"] = "ok"
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    truncated: bool = False
    byte_size: int = 0


# 4. Hypothesis Ranker Output (Rule 6)
class Hypothesis(BaseModel):
    hypothesis_id: str
    root_cause: str
    confidence: float = Field(ge=0.0, le=1.0)
    supporting_evidence_ids: list[str]
    rationale: str


class RankedHypotheses(BaseModel):
    hypotheses: list[Hypothesis] = Field(min_length=1, max_length=3)


# 5. Remediation & Human Approval Contracts (Rules 3, 4, 5)
ActionType = Literal[
    "read_only",
    "config_patch",
    "restart",
    "rollback",
    "scale_down",
]


class RemediationProposal(BaseModel):
    runbook_id: str
    target_hypothesis_id: str
    action_type: ActionType
    command: str
    dry_run_command: str
    revert_command: str | None = None
    expected_metric_check: str
    rationale: str


class ApprovalDecision(BaseModel):
    decision: Literal["approved", "rejected", "timeout"]
    approver: str = "oncall_engineer"
    comment: str = ""
    decided_at: datetime = Field(default_factory=utc_now)


# 6. Audit Trail Entry (Rule 9)
class AuditEntry(BaseModel):
    timestamp: datetime = Field(default_factory=utc_now)
    node: str
    actor: Literal["fixed_code", "model", "human"]
    action: str
    details: dict[str, Any] = Field(default_factory=dict)