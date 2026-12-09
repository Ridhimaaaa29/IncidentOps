"""Local Streamlit dashboard for LG-2 IncidentOps."""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import streamlit as st
from langgraph.types import Command
from incidentops.config import settings
from incidentops.graph import build_graph, get_checkpointer_context
from incidentops.rag.milvus_store import RunbookStore
from incidentops.state import IncidentState
from scripts.seed_milvus import parse_runbook_file


def _ensure_runbooks_seeded() -> None:
    store = RunbookStore()
    files = sorted(Path("runbooks").glob("*.md"))
    if files:
        store.upsert_runbooks([parse_runbook_file(f) for f in files])


def _make_initial_state(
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


def _extract_pending_interrupt(snapshot: Any) -> dict[str, Any] | None:
    for task in getattr(snapshot, "tasks", ()) or ():
        interrupts = getattr(task, "interrupts", ()) or ()
        if interrupts:
            return interrupts[0].value
    return None


async def _run_start_async(
    thread_id: str,
    service: str,
    severity: str,
    engineer: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    _ensure_runbooks_seeded()
    config = {"configurable": {"thread_id": thread_id}}
    initial = _make_initial_state(thread_id, service, severity, engineer)
    async with get_checkpointer_context() as checkpointer:
        graph = build_graph(checkpointer)
        async for _ in graph.astream(initial, config=config, stream_mode="updates"):
            pass
        snapshot = await graph.aget_state(config)
        return dict(snapshot.values), _extract_pending_interrupt(snapshot)


async def _run_load_async(thread_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
    config = {"configurable": {"thread_id": thread_id}}
    async with get_checkpointer_context() as checkpointer:
        graph = build_graph(checkpointer)
        snapshot = await graph.aget_state(config)
        return dict(snapshot.values), _extract_pending_interrupt(snapshot)


async def _run_resume_async(
    thread_id: str,
    decision: str,
    approver: str,
    comment: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    config = {"configurable": {"thread_id": thread_id}}
    cmd = Command(
        resume={
            "decision": decision,
            "approver": approver,
            "comment": comment,
        }
    )
    async with get_checkpointer_context() as checkpointer:
        graph = build_graph(checkpointer)
        async for _ in graph.astream(cmd, config=config, stream_mode="updates"):
            pass
        snapshot = await graph.aget_state(config)
        return dict(snapshot.values), _extract_pending_interrupt(snapshot)


st.set_page_config(page_title="IncidentOps Desk (LG-2)", layout="wide")
st.title("LG-2 IncidentOps — Supervisor-Worker Incident Response Desk")

if "incident_state" not in st.session_state:
    st.session_state.incident_state = {}
if "pending_interrupt" not in st.session_state:
    st.session_state.pending_interrupt = None

with st.sidebar:
    st.header("Incident Trigger & Shift Handover")
    thread_id = st.text_input("Incident Thread ID", value="INC-1001")
    service_choice = st.selectbox(
        "Service",
        options=["checkout-service", "api-gateway", "custom"],
    )
    if service_choice == "custom":
        service = st.text_input("Custom Service Name", value="auth-service")
    else:
        service = service_choice

    severity = st.selectbox("Severity", options=["P1", "P2", "P3", "P4"], index=0)
    assigned_engineer = st.text_input("Assigned Engineer", value="oncall-1")

    col_start, col_load = st.columns(2)
    with col_start:
        if st.button("Start Incident", type="primary", use_container_width=True):
            state, intr = asyncio.run(_run_start_async(thread_id, service, severity, assigned_engineer))
            st.session_state.incident_state = state
            st.session_state.pending_interrupt = intr
    with col_load:
        if st.button("Load / Resume", use_container_width=True):
            state, intr = asyncio.run(_run_load_async(thread_id))
            st.session_state.incident_state = state
            st.session_state.pending_interrupt = intr

state: dict[str, Any] = st.session_state.incident_state
pending_intr: dict[str, Any] | None = st.session_state.pending_interrupt

if not state:
    st.info("Use the sidebar to start a new incident or load an existing `incident_thread_id`.")
    st.stop()

# 1. Pipeline Status & SLA Header
status_label = "Awaiting Human Approval" if pending_intr else state.get("remediation_outcome", "pending").upper()
m1, m2, m3, m4 = st.columns(4)
m1.metric("Status", status_label)
m2.metric("Severity / Service", f"{state.get('severity')} · {state.get('affected_service')}")
m3.metric("Remediation Cycle", f"{state.get('remediation_cycle', 0)} / {state.get('max_cycles', 3)}")

sla_met = state.get("first_hypothesis_sla_met")
elapsed_s = state.get("first_hypothesis_elapsed_s")
sla_text = f"{'MET' if sla_met else 'BREACHED'} ({elapsed_s}s)" if sla_met is not None else "Pending"
m4.metric("2-Min Hypothesis SLA", sla_text)

# 2. Supervisor Route & Diagnosis Join Status
col_sup, col_join = st.columns(2)
with col_sup:
    st.subheader("Supervisor Routing")
    route = state.get("current_route")
    if route:
        st.write(f"**Next Worker:** `{route.next_worker}`")
        st.write(f"**Reason:** {route.reason}")
    if state.get("guard_tripped_reason"):
        st.warning(f"Guard Tripped: `{state['guard_tripped_reason']}`")

with col_join:
    st.subheader("Parallel Diagnosis Join")
    st.write(f"**Join Status:** `{state.get('diagnosis_join_status', 'pending')}`")
    st.write(f"**Assigned Engineer:** `{state.get('assigned_engineer')}`")
    if state.get("escalated"):
        st.error("Incident Escalated to Human with Evidence Pack")

# 3. Human Approval Interrupt Gate
if pending_intr:
    st.divider()
    st.subheader("Human Approval Interrupt Gate")
    st.warning(
        f"Risky action `{pending_intr.get('action_type')}` requires sign-off before execution on "
        f"`{pending_intr.get('service')}`."
    )
    st.markdown("**Planned Command**")
    st.code(pending_intr.get("planned_command", ""), language="bash")

    with st.expander("Dry-Run Output & Evidence Pack", expanded=True):
        st.json(pending_intr.get("dry_run", {}))
        st.json(pending_intr.get("hypotheses", []))

    approver_name = st.text_input("Approver Name", value=assigned_engineer, key="approver_input")
    approver_comment = st.text_input("Approval Comment", value="", key="approver_comment")

    b1, b2, b3 = st.columns(3)
    with b1:
        if st.button("Approve", type="primary", use_container_width=True):
            new_state, new_intr = asyncio.run(
                _run_resume_async(thread_id, "approved", approver_name, approver_comment or "Approved via UI")
            )
            st.session_state.incident_state = new_state
            st.session_state.pending_interrupt = new_intr
            st.rerun()
    with b2:
        if st.button("Reject", use_container_width=True):
            new_state, new_intr = asyncio.run(
                _run_resume_async(thread_id, "rejected", approver_name, approver_comment or "Rejected via UI")
            )
            st.session_state.incident_state = new_state
            st.session_state.pending_interrupt = new_intr
            st.rerun()
    with b3:
        if st.button("Timeout", use_container_width=True):
            new_state, new_intr = asyncio.run(
                _run_resume_async(thread_id, "timeout", approver_name, approver_comment or "Timed out via UI")
            )
            st.session_state.incident_state = new_state
            st.session_state.pending_interrupt = new_intr
            st.rerun()

# 4. Hypotheses & Provenance-Tagged Evidence
st.divider()
col_hyp, col_ev = st.columns(2)
with col_hyp:
    st.subheader("Ranked Hypotheses")
    hyps = state.get("hypotheses", [])
    if not hyps:
        st.caption("No hypotheses ranked yet.")
    for h in hyps:
        st.markdown(f"**{h.hypothesis_id}** (`confidence={h.confidence:.2f}`): {h.root_cause}")
        st.caption(f"Evidence: {', '.join(h.supporting_evidence_ids)} — {h.rationale}")

with col_ev:
    st.subheader("Evidence Log (Provenance)")
    for ev in state.get("evidence_log", []):
        ts = ev.timestamp.strftime("%H:%M:%S UTC")
        st.markdown(
            f"- `{ev.source_tool}` | `{ts}` | status=`{ev.status}` | truncated=`{ev.truncated}` — {ev.summary}"
        )

# 5. Audit Trail & Postmortem Draft
st.divider()
col_aud, col_pm = st.columns(2)
with col_aud:
    st.subheader("Append-Only Audit Trail")
    for entry in state.get("audit_trail", []):
        ts = entry.timestamp.strftime("%H:%M:%S UTC")
        st.markdown(f"- `{ts}` **[{entry.node} · {entry.actor}]** `{entry.action}`")

with col_pm:
    st.subheader("Postmortem Draft")
    if state.get("postmortem_draft"):
        st.info("Draft — Requires Human Review")
        st.markdown(state["postmortem_draft"])
    else:
        st.caption("Postmortem draft will appear once the incident resolves or escalates.")

