"""Incident StateGraph construction and SQLite checkpointing."""

from pathlib import Path
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.graph import END, START, StateGraph
from incidentops.config import settings
from incidentops.nodes.diagnosis import parallel_diagnosis_node
from incidentops.nodes.escalate import escalate_node
from incidentops.nodes.postmortem import postmortem_node
from incidentops.nodes.ranker import hypothesis_ranker_node
from incidentops.nodes.remediation import remediation_node
from incidentops.nodes.supervisor import supervisor_node
from incidentops.nodes.triage import triage_node
from incidentops.state import IncidentState


def _route_after_supervisor(state: IncidentState) -> str:
    route = state.get("current_route")
    if not route:
        return "escalate"
    return route.next_worker


def _route_after_remediation(state: IncidentState) -> str:
    outcome = state.get("remediation_outcome", "continue")
    if outcome == "resolved":
        return "postmortem"
    if outcome == "escalate":
        return "escalate"
    # continue or revert -> return to supervisor for next guarded decision
    return "supervisor"


def build_graph(checkpointer: AsyncSqliteSaver):
    builder = StateGraph(IncidentState)

    builder.add_node("triage", triage_node)
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("parallel_diagnosis", parallel_diagnosis_node)
    builder.add_node("hypothesis_ranker", hypothesis_ranker_node)
    builder.add_node("remediation", remediation_node)
    builder.add_node("escalate", escalate_node)
    builder.add_node("postmortem", postmortem_node)

    builder.add_edge(START, "triage")
    builder.add_edge("triage", "supervisor")

    builder.add_conditional_edges(
        "supervisor",
        _route_after_supervisor,
        {
            "parallel_diagnosis": "parallel_diagnosis",
            "hypothesis_ranker": "hypothesis_ranker",
            "remediation": "remediation",
            "postmortem": "postmortem",
            "escalate": "escalate",
        },
    )

    builder.add_edge("parallel_diagnosis", "hypothesis_ranker")
    builder.add_edge("hypothesis_ranker", "supervisor")

    builder.add_conditional_edges(
        "remediation",
        _route_after_remediation,
        {
            "postmortem": "postmortem",
            "escalate": "escalate",
            "supervisor": "supervisor",
        },
    )

    # Escalate can route to postmortem draft (audit-backed) or end
    builder.add_edge("escalate", "postmortem")
    builder.add_edge("postmortem", END)

    return builder.compile(checkpointer=checkpointer)


def get_checkpointer_context():
    db_path = Path(settings.checkpoint_db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return AsyncSqliteSaver.from_conn_string(str(db_path))