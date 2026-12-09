"""Hypothesis ranking node for remediation selection."""

from datetime import datetime, timezone
from typing import Any
from incidentops.config import settings
from incidentops.guards import make_audit_entry
from incidentops.llm import invoke_structured
from incidentops.schemas import Hypothesis, RankedHypotheses
from incidentops.state import IncidentState


def _fallback_hypotheses(state: IncidentState) -> RankedHypotheses:
    service = state["affected_service"]
    ev_ids = [e.evidence_id for e in state.get("evidence_log", [])]
    joined_text = " ".join(e.summary + " " + str(e.data) for e in state.get("evidence_log", [])).lower()

    if "pool" in joined_text or "too many clients" in joined_text:
        return RankedHypotheses(
            hypotheses=[
                Hypothesis(
                    hypothesis_id="H-1",
                    root_cause=f"Database connection pool exhaustion on {service} after recent rollout",
                    confidence=0.88,
                    supporting_evidence_ids=ev_ids[:3],
                    rationale="Logs show connection pool saturation alongside elevated 5xx/latency and a recent deployment.",
                ),
                Hypothesis(
                    hypothesis_id="H-2",
                    root_cause=f"Upstream latency cascade on {service}",
                    confidence=0.45,
                    supporting_evidence_ids=ev_ids[:1],
                    rationale="Secondary hypothesis if pool exhaustion is symptom rather than primary cause.",
                ),
            ]
        )

    return RankedHypotheses(
        hypotheses=[
            Hypothesis(
                hypothesis_id="H-1",
                root_cause=f"Recent configuration or deployment regression affecting {service}",
                confidence=0.76,
                supporting_evidence_ids=ev_ids[:3],
                rationale="Correlated recent change window with elevated error rate/latency.",
            )
        ]
    )


async def hypothesis_ranker_node(state: IncidentState) -> dict[str, Any]:
    started_at = datetime.fromisoformat(state["started_at_iso"])
    elapsed_s = (datetime.now(timezone.utc) - started_at).total_seconds()
    sla_met = elapsed_s <= settings.first_hypothesis_sla_seconds

    evidence_summaries = [
        {"id": e.evidence_id, "tool": e.source_tool, "status": e.status, "summary": e.summary}
        for e in state.get("evidence_log", [])
    ]

    ranked = await invoke_structured(
        RankedHypotheses,
        system_prompt=(
            "You are an incident Hypothesis Ranker. Rank root-cause hypotheses from most to least likely "
            "using only the provided evidence IDs and assign realistic confidence scores (0.0 to 1.0)."
        ),
        user_prompt=f"Service={state['affected_service']}, Severity={state['severity']}, Evidence={evidence_summaries}",
        fallback_factory=lambda: _fallback_hypotheses(state),
    )

    audit = make_audit_entry(
        node="hypothesis_ranker",
        actor="model",
        action="ranked_hypotheses",
        details={
            "elapsed_s": round(elapsed_s, 2),
            "sla_limit_s": settings.first_hypothesis_sla_seconds,
            "sla_met": sla_met,
            "hypotheses": [h.model_dump() for h in ranked.hypotheses],
        },
    )

    return {
        "hypotheses": ranked.hypotheses,
        "first_hypothesis_elapsed_s": round(elapsed_s, 2),
        "first_hypothesis_sla_met": sla_met,
        "audit_trail": [audit],
    }