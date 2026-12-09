"""Interactive CLI for starting and resuming incident workflows."""

import argparse
import asyncio
from datetime import datetime, timezone
from pathlib import Path
from langgraph.types import Command
from incidentops.config import settings
from incidentops.graph import build_graph, get_checkpointer_context
from incidentops.rag.milvus_store import RunbookStore
from incidentops.state import IncidentState
from scripts.seed_milvus import parse_runbook_file


def ensure_runbooks_seeded() -> None:
    store = RunbookStore()
    files = sorted(Path("runbooks").glob("*.md"))
    records = [parse_runbook_file(f) for f in files]
    store.upsert_runbooks(records)


def make_initial_state(
    thread_id: str,
    service: str,
    severity: str,
    engineer: str,
) -> IncidentState:
    return {
        "incident_thread_id": thread_id,
        "alert_payload": {
            "alert_id": f"ALT-{thread_id}",
            "service": service,
            "severity": severity,
            "message": f"Elevated errors and latency detected on {service}",
        },
        "started_at_iso": datetime.now(timezone.utc).isoformat(),
        "severity": severity,  # type: ignore[typeddict-item]
        "affected_service": service,
        "current_route": None,
        "route_history": [],
        "guard_tripped_reason": None,
        "evidence_log": [],
        "diagnosis_join_status": "pending",
        "first_hypothesis_elapsed_s": None,
        "first_hypothesis_sla_met": None,
        "hypotheses": [],
        "remediation_cycle": 0,
        "max_cycles": settings.max_remediation_cycles,
        "current_proposal": None,
        "dry_run_passed": False,
        "is_risky_action": False,
        "approval_decision": None,
        "remediation_outcome": "pending",
        "escalated": False,
        "escalation_pack": None,
        "assigned_engineer": engineer,
        "postmortem_draft": None,
        "requires_postmortem_review": False,
        "audit_trail": [],
    }


async def run_flow(
    thread_id: str,
    service: str,
    severity: str,
    engineer: str,
    resume_decision: str | None,
) -> None:
    ensure_runbooks_seeded()
    config = {"configurable": {"thread_id": thread_id}}

    async with get_checkpointer_context() as checkpointer:
        graph = build_graph(checkpointer)

        if resume_decision:
            input_obj: IncidentState | Command = Command(
                resume={
                    "decision": resume_decision,
                    "approver": engineer,
                    "comment": f"CLI handover decision={resume_decision} by {engineer}",
                }
            )
        else:
            input_obj = make_initial_state(thread_id, service, severity, engineer)

        async for event in graph.astream(input_obj, config=config, stream_mode="updates"):
            for node_name, payload in event.items():
                if node_name == "__interrupt__":
                    interrupt_data = payload[0].value if payload else {}
                    print("\n=== HUMAN APPROVAL INTERRUPT TRIGGERED ===")
                    print(f"Thread ID: {thread_id} | Handover Engineer: {engineer}")
                    print("Evidence Pack:", interrupt_data)
                    print(
                        f"\nTo resume this exact incident thread, run:\n"
                        f"  python -m scripts.run_incident --thread-id {thread_id} --engineer {engineer} --resume approved\n"
                        f"  (or --resume rejected / --resume timeout)"
                    )
                    return
                print(f"[node={node_name}] updated keys: {list(payload.keys())}")

        snapshot = await graph.aget_state(config)
        final_state = snapshot.values
        print("\n=== FINAL INCIDENT SUMMARY ===")
        print(f"Thread ID: {final_state.get('incident_thread_id')}")
        print(f"Outcome: {final_state.get('remediation_outcome')} | Escalated: {final_state.get('escalated')}")
        print(
            f"First Hypothesis SLA Met: {final_state.get('first_hypothesis_sla_met')} "
            f"({final_state.get('first_hypothesis_elapsed_s')}s)"
        )
        print(f"Audit Entries Count: {len(final_state.get('audit_trail', []))}")
        print("\n--- POSTMORTEM DRAFT ---")
        print(final_state.get("postmortem_draft", "No postmortem generated."))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run LG-2 IncidentOps locally.")
    parser.add_argument("--thread-id", default="INC-1001", help="Incident thread ID for persistence/handover")
    parser.add_argument("--service", default="checkout-service", help="Affected service")
    parser.add_argument("--severity", default="P1", choices=["P1", "P2", "P3", "P4"])
    parser.add_argument("--engineer", default="oncall-1", help="Current on-call engineer handling/resuming")
    parser.add_argument(
        "--resume",
        default=None,
        choices=["approved", "rejected", "timeout"],
        help="Resume a paused incident thread with an approval decision",
    )
    args = parser.parse_args()
    asyncio.run(run_flow(args.thread_id, args.service, args.severity, args.engineer, args.resume))


if __name__ == "__main__":
    main()