"""Presentation layer for Streamlit dashboard for LG-2 IncidentOps."""

import asyncio
import html
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import os

import streamlit as st
# Load Streamlit Cloud secrets before initializing application settings.
try:
    if st.secrets.get("GROQ_API_KEY"):
        os.environ["GROQ_API_KEY"] = str(st.secrets["GROQ_API_KEY"])

    if st.secrets.get("LLM_MODEL"):
        os.environ["LLM_MODEL"] = str(st.secrets["LLM_MODEL"])
except Exception:
    # Local development can continue using the .env file.
    pass
from langgraph.types import Command

from incidentops.config import settings
from incidentops.graph import build_graph, get_checkpointer_context
from incidentops.rag.milvus_store import RunbookStore
from incidentops.state import IncidentState
from incidentops.rag.runbook_parser import parse_runbook_file


# ---------------------------------------------------------------------------
# Backend orchestration: start, load, resume.
# ---------------------------------------------------------------------------

def _ensure_runbooks_seeded() -> None:
    store = RunbookStore()
    files = sorted(Path("runbooks").glob("*.md"))
    if files:
        store.upsert_runbooks([parse_runbook_file(file) for file in files])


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


async def _run_load_async(
    thread_id: str,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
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
    command = Command(
        resume={
            "decision": decision,
            "approver": approver,
            "comment": comment,
        }
    )
    async with get_checkpointer_context() as checkpointer:
        graph = build_graph(checkpointer)
        async for _ in graph.astream(command, config=config, stream_mode="updates"):
            pass
        snapshot = await graph.aget_state(config)
        return dict(snapshot.values), _extract_pending_interrupt(snapshot)


# ---------------------------------------------------------------------------
# Presentation helpers.
# ---------------------------------------------------------------------------

def _get(item: Any, key: str, default: Any = None) -> Any:
    """Read a field from either a Pydantic model or a dictionary."""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def _as_text(value: Any, default: str = "—") -> str:
    if value is None or value == "":
        return default
    return str(value)


def _status_tone(status: str) -> str:
    value = status.lower()
    if any(word in value for word in ("resolved", "complete", "approved", "met")):
        return "good"
    if any(word in value for word in ("awaiting", "pending", "partial", "timeout")):
        return "warn"
    if any(word in value for word in ("escalated", "failed", "error", "breached", "rejected")):
        return "bad"
    return "neutral"


def _render_status(label: str, status: str) -> None:
    tone = _status_tone(status)
    st.markdown(
        f'<div class="status-pill {tone}"><span class="status-dot"></span>'
        f'<span>{label}: {status}</span></div>',
        unsafe_allow_html=True,
    )


def _render_hypothesis(hypothesis: Any, index: int) -> None:
    confidence = float(_get(hypothesis, "confidence", 0.0) or 0.0)
    confidence_pct = max(0, min(100, int(confidence * 100)))
    evidence_ids = _get(hypothesis, "supporting_evidence_ids", []) or []
    title = _as_text(_get(hypothesis, "root_cause"), "Unspecified hypothesis")
    rationale = _as_text(_get(hypothesis, "rationale"), "No rationale provided.")
    hypothesis_id = _as_text(_get(hypothesis, "hypothesis_id"), f"H-{index + 1}")

    with st.container(border=True):
        top_left, top_right = st.columns([5, 1])
        with top_left:
            st.markdown(f"**{hypothesis_id} · {title}**")
        with top_right:
            st.markdown(f'<div class="confidence">{confidence_pct}%</div>', unsafe_allow_html=True)
        st.progress(confidence_pct / 100)
        st.caption(rationale)
        if evidence_ids:
            st.caption("Supporting evidence: " + " · ".join(str(item) for item in evidence_ids))
        else:
            st.caption("No supporting evidence IDs attached.")


def _render_evidence(evidence: Any, index: int) -> None:
    source = _as_text(_get(evidence, "source_tool"), "unknown source")
    status = _as_text(_get(evidence, "status"), "unknown")
    summary = _as_text(_get(evidence, "summary"), "No summary available.")
    evidence_id = _as_text(_get(evidence, "evidence_id"), f"evidence-{index + 1}")
    timestamp = _get(evidence, "timestamp")
    if hasattr(timestamp, "strftime"):
        timestamp_text = timestamp.strftime("%H:%M:%S UTC")
    else:
        timestamp_text = _as_text(timestamp, "time unavailable")

    with st.expander(f"{source.replace('_', ' ').title()}  ·  {status.upper()}  ·  {evidence_id}"):
        st.caption(timestamp_text)
        st.write(summary)
        data = _get(evidence, "data", {}) or {}
        if data:
            st.json(data)


def _render_audit_entry(entry: Any) -> None:
    timestamp = _get(entry, "timestamp")
    if hasattr(timestamp, "strftime"):
        timestamp_text = timestamp.strftime("%H:%M:%S UTC")
    else:
        timestamp_text = _as_text(timestamp, "time unavailable")
    node = _as_text(_get(entry, "node"), "workflow")
    actor = _as_text(_get(entry, "actor"), "system")
    action = _as_text(_get(entry, "action"), "event")
    details = _get(entry, "details", {}) or {}
    st.markdown(
        f'<div class="timeline-row"><div class="timeline-time">{timestamp_text}</div>'
        f'<div class="timeline-marker"></div><div class="timeline-copy">'
        f'<strong>{action.replace("_", " ").title()}</strong>'
        f'<div>{node} · {actor}</div></div></div>',
        unsafe_allow_html=True,
    )
    if details:
        with st.expander("View event details"):
            st.json(details)


# ---------------------------------------------------------------------------
# Page configuration and styling.
# ---------------------------------------------------------------------------

st.set_page_config(
    page_title="IncidentOps | Response Command Center",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    @import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap');

    :root {
        --io-bg: #0b1220;
        --io-panel: #111c2e;
        --io-panel-2: #16243a;
        --io-border: #26364d;
        --io-text: #e8eef7;
        --io-muted: #91a2b8;
        --io-accent: #65a8ff;
        --io-green: #37c995;
        --io-amber: #f4bd55;
        --io-red: #ff6b78;
    }

    html, body, [class*="css"] {
        font-family: 'DM Sans', sans-serif;
    }
    .stApp {
        background:
            radial-gradient(circle at 82% 0%, rgba(42, 91, 150, .16), transparent 28rem),
            var(--io-bg);
        color: var(--io-text);
    }
    [data-testid="stHeader"] { background: rgba(11,18,32,.88); }
    [data-testid="stSidebar"] {
        background: #0e1929;
        border-right: 1px solid var(--io-border);
    }
    [data-testid="stSidebar"] > div { padding-top: 1.2rem; }
    h1, h2, h3 {
        font-family: 'Space Grotesk', sans-serif !important;
        letter-spacing: -.025em;
    }
    h1 { font-size: 1.75rem !important; }
    h2 { font-size: 1.22rem !important; }
    h3 { font-size: 1.02rem !important; }
    p, label, li { color: var(--io-text); }
    [data-testid="stMetric"] {
        background: linear-gradient(145deg, #15243a, #101b2c);
        border: 1px solid var(--io-border);
        padding: 1rem 1.1rem;
        border-radius: 14px;
    }
    [data-testid="stMetricLabel"] { color: var(--io-muted) !important; }
    [data-testid="stMetricValue"] {
        color: var(--io-text) !important;
        font-family: 'Space Grotesk', sans-serif;
    }
    [data-testid="stVerticalBlockBorderWrapper"] {
        background: rgba(17, 28, 46, .72);
        border-color: var(--io-border) !important;
        border-radius: 14px !important;
    }
    .hero {
        padding: 1.2rem 1.4rem;
        border: 1px solid var(--io-border);
        border-radius: 18px;
        background: linear-gradient(115deg, rgba(28,48,76,.95), rgba(17,28,46,.92));
        margin-bottom: 1.1rem;
    }
    .eyebrow {
        color: #8ebcff;
        text-transform: uppercase;
        letter-spacing: .14em;
        font-size: .68rem;
        font-weight: 700;
        margin-bottom: .35rem;
    }
    .hero-title {
        font-family: 'Space Grotesk', sans-serif;
        color: #f2f6fc;
        font-size: 1.65rem;
        font-weight: 700;
        margin: 0;
    }
    .hero-subtitle { color: #a8b8cd; margin-top: .3rem; font-size: .9rem; }
    .status-pill {
        display: inline-flex; align-items: center; gap: .48rem;
        padding: .42rem .72rem; border-radius: 999px;
        font-size: .78rem; font-weight: 700;
        border: 1px solid var(--io-border); background: #17263a;
    }
    .status-dot { width: .48rem; height: .48rem; border-radius: 50%; background: #91a2b8; }
    .status-pill.good { color: #83e3bd; border-color: rgba(55,201,149,.35); }
    .status-pill.good .status-dot { background: var(--io-green); }
    .status-pill.warn { color: #ffd27b; border-color: rgba(244,189,85,.35); }
    .status-pill.warn .status-dot { background: var(--io-amber); }
    .status-pill.bad { color: #ff9aa3; border-color: rgba(255,107,120,.35); }
    .status-pill.bad .status-dot { background: var(--io-red); }
    .status-pill.neutral { color: #c2d0e2; }
    .confidence {
        color: #8fc3ff; font-family: 'Space Grotesk', sans-serif;
        font-size: 1.25rem; font-weight: 700; text-align: right;
    }
    .section-kicker {
        color: var(--io-muted); text-transform: uppercase;
        letter-spacing: .12em; font-size: .68rem; font-weight: 700;
        margin-bottom: .35rem;
    }
    .approval-banner {
        border: 1px solid rgba(244,189,85,.42);
        background: linear-gradient(100deg, rgba(112,78,24,.28), rgba(31,39,51,.8));
        padding: 1rem 1.15rem; border-radius: 14px; margin: .5rem 0 1rem;
    }
    .approval-title { color: #ffda91; font-weight: 700; font-size: 1.05rem; }
    .approval-copy { color: #c4cedb; font-size: .85rem; margin-top: .25rem; }
    .command {
        background: #080f1b; border: 1px solid #2a3b52;
        border-radius: 10px; padding: .8rem 1rem;
        color: #c7e0ff; font-family: Consolas, monospace; font-size: .83rem;
        overflow-wrap: anywhere;
    }
    .timeline-row { display: flex; gap: .8rem; min-height: 3.2rem; }
    .timeline-time { color: var(--io-muted); font-size: .72rem; min-width: 6.2rem; padding-top: .12rem; }
    .timeline-marker { width: .55rem; height: .55rem; background: var(--io-accent); border-radius: 50%; margin-top: .32rem; flex: 0 0 auto; box-shadow: 0 0 0 4px rgba(101,168,255,.12); }
    .timeline-copy { border-left: 1px solid #2b3c53; margin-left: -1.08rem; padding: 0 0 1rem 1.35rem; color: var(--io-muted); font-size: .78rem; flex: 1; }
    .timeline-copy strong { color: var(--io-text); font-size: .85rem; }
    div.stButton > button {
        border-radius: 10px; min-height: 2.65rem; font-weight: 700;
        border: 1px solid #344760;
    }
    div.stButton > button[kind="primary"] {
        background: #2878d4; border-color: #2878d4; color: white;
    }
    div.stButton > button:hover { border-color: #78b6ff; color: white; }
    [data-testid="stTabs"] button { font-weight: 600; }
    [data-testid="stExpander"] { border-color: var(--io-border); border-radius: 10px; }
    .footnote { color: var(--io-muted); font-size: .72rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------------------------------------------------------------------------
# Sidebar: incident intake and handover.
# ---------------------------------------------------------------------------

with st.sidebar:
    st.markdown("## 🛡️ IncidentOps")
    st.caption("RESPONSE COMMAND CENTER")
    st.divider()

    st.markdown("#### Incident intake")
    thread_id = st.text_input("Incident ID", value="INC-1001")
    service_choice = st.selectbox(
        "Affected service",
        options=["checkout-service", "api-gateway", "custom"],
    )
    if service_choice == "custom":
        service = st.text_input("Custom service name", value="auth-service")
    else:
        service = service_choice

    severity = st.selectbox("Severity", options=["P1", "P2", "P3", "P4"], index=0)
    assigned_engineer = st.text_input("On-call engineer", value="oncall-1")

    st.markdown("#### Incident controls")
    start_col, load_col = st.columns(2)
    with start_col:
        start_clicked = st.button("＋ New incident", type="primary", use_container_width=True)
    with load_col:
        load_clicked = st.button("Load incident", use_container_width=True)

    st.divider()
    st.markdown("#### Environment")
    st.caption("LangGraph orchestration · Streamlit interface")
    st.caption("Demo mode: observability and remediation tools use sample/simulated operations.")


if "incident_state" not in st.session_state:
    st.session_state.incident_state = {}
if "pending_interrupt" not in st.session_state:
    st.session_state.pending_interrupt = None

if start_clicked:
    if not thread_id.strip() or not service.strip():
        st.sidebar.error("Incident ID and service are required.")
    else:
        try:
            with st.spinner("Running incident triage and response workflow..."):
                state, interrupt_value = asyncio.run(
                    _run_start_async(thread_id.strip(), service.strip(), severity, assigned_engineer.strip())
                )
            st.session_state.incident_state = state
            st.session_state.pending_interrupt = interrupt_value
            st.rerun()
        except Exception as exc:
            st.sidebar.error(f"Could not start incident: {exc}")

if load_clicked:
    try:
        with st.spinner("Loading saved incident state..."):
            state, interrupt_value = asyncio.run(_run_load_async(thread_id.strip()))
        if not state:
            st.sidebar.warning("No saved incident was found for that ID.")
        else:
            st.session_state.incident_state = state
            st.session_state.pending_interrupt = interrupt_value
            st.rerun()
    except Exception as exc:
        st.sidebar.error(f"Could not load incident: {exc}")


state: dict[str, Any] = st.session_state.incident_state
pending_intr: dict[str, Any] | None = st.session_state.pending_interrupt

if not state:
    st.markdown(
        """
        <div class="hero">
          <div class="eyebrow">Incident response · Supervisor-worker orchestration</div>
          <div class="hero-title">Stay ahead of service disruptions.</div>
          <div class="hero-subtitle">Start an incident to triage alerts, collect diagnostic evidence,
          rank root-cause hypotheses and coordinate a guarded remediation workflow.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.info("Choose a service and select **New incident** in the sidebar, or load a previously saved incident.")
    st.stop()


# ---------------------------------------------------------------------------
# Main incident header and key operational indicators.
# ---------------------------------------------------------------------------

incident_id = _as_text(state.get("incident_thread_id"), thread_id)
service_name = _as_text(state.get("affected_service"), service)
severity_value = _as_text(state.get("severity"), severity)
outcome = _as_text(state.get("remediation_outcome"), "pending").replace("_", " ").title()
status_label = "Awaiting human approval" if pending_intr else outcome
sla_met = state.get("first_hypothesis_sla_met")
elapsed_s = state.get("first_hypothesis_elapsed_s")
sla_label = (
    f"{float(elapsed_s):.2f}s" if elapsed_s is not None else "Pending"
)

st.markdown(
    f"""
    <div class="hero">
      <div class="eyebrow">Incident response desk · {html.escape(incident_id)}</div>
      <div class="hero-title">{html.escape(service_name)}</div>
      <div class="hero-subtitle">Supervisor-worker incident response · Assigned to
      {html.escape(_as_text(state.get("assigned_engineer"), "unassigned"))}</div>
    </div>
    """,
    unsafe_allow_html=True,
)

header_left, header_right = st.columns([3, 1])
with header_left:
    _render_status("Incident status", status_label)
with header_right:
    _render_status("Severity", severity_value)

m1, m2, m3, m4 = st.columns(4)
m1.metric("Remediation cycle", f"{state.get('remediation_cycle', 0)} / {state.get('max_cycles', 3)}")
m2.metric("First hypothesis", sla_label)
m3.metric("Diagnosis workers", _as_text(state.get("diagnosis_join_status", "pending")).replace("_", " ").title())
m4.metric("Evidence collected", len(state.get("evidence_log", []) or []))

if sla_met is True:
    st.caption("✓ First-hypothesis SLA met.")
elif sla_met is False:
    st.caption("! First-hypothesis SLA breached.")
else:
    st.caption("First-hypothesis SLA is measured once a hypothesis is generated.")


# ---------------------------------------------------------------------------
# Human approval is the primary action when the graph is interrupted.
# ---------------------------------------------------------------------------

if pending_intr:
    st.markdown(
        """
        <div class="approval-banner">
          <div class="approval-title">Approval required before remediation</div>
          <div class="approval-copy">The workflow has paused at a human-in-the-loop
          checkpoint. Review the proposed operation and its dry-run evidence before deciding.</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    approval_left, approval_right = st.columns([3, 2])
    with approval_left:
        st.markdown("**Proposed operation**")
        st.markdown(
            f'<div class="command">{_as_text(pending_intr.get("planned_command"), "No command supplied.")}</div>',
            unsafe_allow_html=True,
        )
        st.caption(
            f"Action: {_as_text(pending_intr.get('action_type'), 'unspecified')} · "
            f"Target: {_as_text(pending_intr.get('service'), service_name)}"
        )
    with approval_right:
        st.markdown("**Approval context**")
        st.write("Risky operations require explicit human authorization.")
        st.write(f"Approver: {_as_text(state.get('assigned_engineer'), 'unassigned')}")

    with st.expander("Review dry-run output and evidence", expanded=False):
        st.json(pending_intr.get("dry_run", {}))
        hypotheses_for_gate = pending_intr.get("hypotheses", [])
        if hypotheses_for_gate:
            st.markdown("**Hypotheses considered**")
            for hypothesis in hypotheses_for_gate:
                st.write(
                    f"• {_as_text(_get(hypothesis, 'root_cause'))} "
                    f"({_get(hypothesis, 'confidence', 0):.0%} confidence)"
                )

    with st.form("human_approval_form", clear_on_submit=False):
        approver_name = st.text_input(
            "Approver name",
            value=_as_text(state.get("assigned_engineer"), "oncall-1"),
        )
        approver_comment = st.text_area(
            "Decision notes",
            placeholder="Record why this operation is approved or rejected...",
            height=80,
        )
        approve_col, reject_col, timeout_col = st.columns(3)
        with approve_col:
            approve_submit = st.form_submit_button("Approve operation", type="primary", use_container_width=True)
        with reject_col:
            reject_submit = st.form_submit_button("Reject operation", use_container_width=True)
        with timeout_col:
            timeout_submit = st.form_submit_button("Escalate / timeout", use_container_width=True)

    decision = None
    if approve_submit:
        decision = "approved"
    elif reject_submit:
        decision = "rejected"
    elif timeout_submit:
        decision = "timeout"

    if decision:
        try:
            with st.spinner(f"Resuming workflow: {decision}..."):
                new_state, new_interrupt = asyncio.run(
                    _run_resume_async(
                        incident_id,
                        decision,
                        approver_name.strip() or "unspecified-approver",
                        approver_comment.strip() or f"{decision.title()} via IncidentOps UI",
                    )
                )
            st.session_state.incident_state = new_state
            st.session_state.pending_interrupt = new_interrupt
            st.rerun()
        except Exception as exc:
            st.error(f"Could not submit approval decision: {exc}")


# ---------------------------------------------------------------------------
# Tabs keep the operator-facing view clear while retaining technical detail.
# ---------------------------------------------------------------------------

overview_tab, diagnosis_tab, workflow_tab, audit_tab = st.tabs(
    ["Overview", "Diagnosis & evidence", "Response workflow", "Audit & postmortem"]
)

with overview_tab:
    st.subheader("Incident overview")
    overview_left, overview_right = st.columns([1.15, 1])

    with overview_left:
        st.markdown("##### Current routing")
        route = state.get("current_route")
        if route:
            next_worker = _as_text(_get(route, "next_worker"), "not assigned")
            reason = _as_text(_get(route, "reason"), "No routing reason recorded.")
            st.markdown(f"**Next worker:** `{next_worker}`")
            st.write(reason)
        else:
            st.caption("No active supervisor route is recorded.")

        if state.get("guard_tripped_reason"):
            st.warning(f"Guardrail triggered: {state['guard_tripped_reason']}")

    with overview_right:
        st.markdown("##### Incident health")
        if state.get("escalated"):
            st.error("Escalated for human intervention.")
        elif pending_intr:
            st.warning("Paused safely pending human approval.")
        elif outcome.lower() == "resolved":
            st.success("Incident marked as resolved.")
        else:
            _render_status("Workflow outcome", outcome)

        st.write(f"**Assigned engineer:** {_as_text(state.get('assigned_engineer'))}")
        st.write(f"**Diagnosis join:** {_as_text(state.get('diagnosis_join_status')).replace('_', ' ').title()}")

    st.markdown("##### Response summary")
    hypotheses = state.get("hypotheses", []) or []
    if hypotheses:
        best = hypotheses[0]
        st.info(
            f"Leading hypothesis: {_as_text(_get(best, 'root_cause'))} "
            f"({_get(best, 'confidence', 0):.0%} confidence)."
        )
    else:
        st.caption("The workflow has not produced a ranked hypothesis yet.")

    st.markdown(
        '<div class="footnote">Demo environment: observability inputs are sample fixtures and '
        'remediation execution/verification are simulated. No production infrastructure is modified.</div>',
        unsafe_allow_html=True,
    )


with diagnosis_tab:
    st.subheader("Root-cause analysis")
    hypotheses = state.get("hypotheses", []) or []
    if hypotheses:
        for index, hypothesis in enumerate(hypotheses):
            _render_hypothesis(hypothesis, index)
    else:
        st.info("Hypotheses will appear after diagnostic evidence has been collected and ranked.")

    st.divider()
    evidence = state.get("evidence_log", []) or []
    evidence_header_left, evidence_header_right = st.columns([3, 1])
    with evidence_header_left:
        st.markdown("##### Diagnostic evidence")
        st.caption("Each item retains its originating tool, status and supporting data.")
    with evidence_header_right:
        st.metric("Evidence items", len(evidence))

    if evidence:
        for index, item in enumerate(evidence):
            _render_evidence(item, index)
    else:
        st.caption("No diagnostic evidence has been recorded yet.")


with workflow_tab:
    st.subheader("Supervisor-worker execution")
    route_history = state.get("route_history", []) or []
    stages = [
        ("Triage", True),
        ("Supervisor routing", bool(route_history or state.get("current_route"))),
        ("Parallel diagnosis", bool(state.get("evidence_log"))),
        ("Hypothesis ranking", bool(state.get("hypotheses"))),
        ("Remediation", bool(state.get("current_proposal") or state.get("remediation_cycle"))),
        ("Postmortem", bool(state.get("postmortem_draft"))),
    ]
    stage_cols = st.columns(3)
    for index, (stage, completed) in enumerate(stages):
        with stage_cols[index % 3]:
            with st.container(border=True):
                _render_status(stage, "Complete" if completed else "Waiting")


    st.markdown("##### Routing history")

    audit_entries = state.get("audit_trail", []) or []

    routing_events = [
        entry
        for entry in audit_entries
        if _get(entry, "node") == "supervisor"
        and _get(entry, "action") == "routed_worker"
    ]

    if routing_events:
        for index, entry in enumerate(routing_events, start=1):
            details = _get(entry, "details", {}) or {}

            worker = _as_text(
                _get(details, "effective_worker"),
                "Unknown worker",
            )

            reason = _as_text(
                _get(details, "reason"),
                "No routing reason recorded.",
            )

            actor = _as_text(_get(entry, "actor"), "unknown")
            guard = _get(details, "guard_tripped")

            with st.container(border=True):
                st.markdown(
                    f"**{index}. {worker.replace('_', ' ').title()}**"
                )
                st.caption(f"Decision made by: {actor}")
                st.write(reason)

                if guard:
                    st.warning(f"Routing guard: {guard}")
    else:
        st.caption(
            "Routing decisions will appear as the supervisor delegates work."
        )


    proposal = state.get("current_proposal")
    if proposal:
        st.divider()
        st.markdown("##### Latest remediation proposal")
        st.write(f"**Action:** {_as_text(_get(proposal, 'action_type'))}")
        st.write(f"**Rationale:** {_as_text(_get(proposal, 'rationale'))}")
        with st.expander("Proposal details"):
            st.json(proposal.model_dump() if hasattr(proposal, "model_dump") else proposal)


with audit_tab:
    st.subheader("Append-only audit trail")
    audit_entries = state.get("audit_trail", []) or []
    st.caption(f"{len(audit_entries)} recorded workflow events")
    if audit_entries:
        for entry in reversed(audit_entries):
            _render_audit_entry(entry)
    else:
        st.caption("Audit events will appear as workflow nodes execute.")

    st.divider()
    st.subheader("Postmortem draft")
    postmortem = state.get("postmortem_draft")
    if postmortem:
        if state.get("requires_postmortem_review"):
            st.warning("Draft prepared — human review required.")
        else:
            st.info("Postmortem draft")
        st.markdown(postmortem)
    else:
        st.caption("A postmortem draft will be available after resolution or escalation.")

st.divider()
st.markdown(
    '<div class="footnote">IncidentOps · Supervisor-Worker Incident Response Desk · '
    'Human approval is required for configured risky actions.</div>',
    unsafe_allow_html=True,
)
