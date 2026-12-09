"""Known-incident replay and independent retrieval/routing evaluation tests."""

from datetime import datetime, timezone
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from incidentops.config import settings
from incidentops.guards import apply_repeat_route_guard
import incidentops.nodes.remediation as remediation_mod
from incidentops.nodes.supervisor import supervisor_node
from incidentops.rag.milvus_store import RunbookStore
from incidentops.schemas import Hypothesis, SupervisorRoute
from incidentops.state import IncidentState
from incidentops.graph import build_graph


def _seed_temp_store(tmp_path) -> RunbookStore:
    db_file = tmp_path / "test_milvus.db"
    store = RunbookStore(db_path=str(db_file))
    store.upsert_runbooks(
        [
            {
                "runbook_id": "RB-DB-001",
                "service": "checkout-service",
                "severity": "P1",
                "title": "Checkout DB Connection Pool Exhaustion",
                "content": "too many clients already pool_size=20 restart deployment",
            },
            {
                "runbook_id": "RB-GW-002",
                "service": "api-gateway",
                "severity": "P2",
                "title": "API Gateway Canary Rollback",
                "content": "502 Bad Gateway canary weight rollout undo",
            },
            {
                "runbook_id": "RB-AUTH-003",
                "service": "auth-service",
                "severity": "P2",
                "title": "Auth Service Token Cache Eviction",
                "content": "redis cache miss spike scale_down or flush",
            },
        ]
    )
    return store


def _make_state(
    thread_id: str,
    service: str,
    severity: str,
    *,
    max_cycles: int = 3,
    extra_alert: dict | None = None,
) -> IncidentState:
    alert = {
        "alert_id": f"ALT-{thread_id}",
        "service": service,
        "severity": severity,
        "message": f"Elevated errors on {service}",
    }
    if extra_alert:
        alert.update(extra_alert)

    return {
        "incident_thread_id": thread_id,
        "alert_payload": alert,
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
        "max_cycles": max_cycles,
        "current_proposal": None,
        "dry_run_passed": False,
        "is_risky_action": False,
        "approval_decision": None,
        "remediation_outcome": "pending",
        "escalated": False,
        "escalation_pack": None,
        "assigned_engineer": "oncall-1",
        "postmortem_draft": None,
        "requires_postmortem_review": False,
        "audit_trail": [],
    }


def test_milvus_retrieval_evaluates_independently(tmp_path):
    store = _seed_temp_store(tmp_path)

    cases = [
        ("too many clients already pool exhaustion", "checkout-service", "RB-DB-001"),
        ("502 Bad Gateway after canary weight change", "api-gateway", "RB-GW-002"),
        ("redis cache miss spike", "auth-service", "RB-AUTH-003"),
    ]
    for query, service, expected_id in cases:
        hits = store.search(query=query, service=service, top_k=1)
        assert len(hits) == 1
        assert hits[0]["runbook_id"] == expected_id


@pytest.mark.asyncio
async def test_supervisor_routing_evaluates_independently(monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")

    base = _make_state("INC-ROUTE-1", "checkout-service", "P1")
    out1 = await supervisor_node(base)
    assert out1["current_route"].next_worker == "parallel_diagnosis"

    base["evidence_log"] = []  # type: ignore[typeddict-item]
    out_rank = await supervisor_node(
        {
            **base,
            "evidence_log": ["dummy"],  # type: ignore[typeddict-item]
            "route_history": ["parallel_diagnosis"],
        }
    )
    assert out_rank["current_route"].next_worker == "hypothesis_ranker"

    out_rem = await supervisor_node(
        {
            **base,
            "evidence_log": ["dummy"],  # type: ignore[typeddict-item]
            "hypotheses": [
                Hypothesis(
                    hypothesis_id="H-1",
                    root_cause="DB pool exhaustion",
                    confidence=0.9,
                    supporting_evidence_ids=["ev-1"],
                    rationale="Pool full",
                )
            ],
            "route_history": ["parallel_diagnosis", "hypothesis_ranker"],
        }
    )
    assert out_rem["current_route"].next_worker == "remediation"


def test_repeat_route_guard_blocks_duplicate_diagnosis():
    proposed = SupervisorRoute(next_worker="parallel_diagnosis", reason="Check again")
    guarded, trip = apply_repeat_route_guard(
        proposed_route=proposed,
        route_history=["parallel_diagnosis"],
        has_hypotheses=False,
        remediation_cycle=0,
        max_cycles=3,
    )
    assert trip == "repeat_parallel_diagnosis"
    assert guarded.next_worker == "hypothesis_ranker"


@pytest.mark.asyncio
async def test_replay_scenario_checkout_db_pool_resolved(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_temp_store(tmp_path))

    cp_path = tmp_path / "cp_checkout.sqlite"
    config = {"configurable": {"thread_id": "INC-REPLAY-1"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        initial = _make_state("INC-REPLAY-1", "checkout-service", "P1")

        # First run pauses at human approval interrupt for risky 'restart'
        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        # Resume as handover engineer approving the restart
        resume_cmd = Command(
            resume={"decision": "approved", "approver": "oncall-2", "comment": "Approved DB pool restart"}
        )
        async for _ in graph.astream(resume_cmd, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["severity"] == "P1"
        assert final["affected_service"] == "checkout-service"
        assert final["first_hypothesis_sla_met"] is True
        assert final["current_proposal"].runbook_id == "RB-DB-001"
        assert final["current_proposal"].action_type == "restart"
        assert final["remediation_outcome"] == "resolved"
        assert final["escalated"] is False
        assert final["requires_postmortem_review"] is True
        assert "RB-DB-001" in final["postmortem_draft"]


@pytest.mark.asyncio
async def test_replay_scenario_api_gateway_canary_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_temp_store(tmp_path))

    cp_path = tmp_path / "cp_gateway.sqlite"
    config = {"configurable": {"thread_id": "INC-REPLAY-2"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        initial = _make_state("INC-REPLAY-2", "api-gateway", "P2")

        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        resume_cmd = Command(
            resume={"decision": "approved", "approver": "oncall-1", "comment": "Rollback canary"}
        )
        async for _ in graph.astream(resume_cmd, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["affected_service"] == "api-gateway"
        assert final["current_proposal"].runbook_id == "RB-GW-002"
        assert final["current_proposal"].action_type == "rollback"
        assert final["remediation_outcome"] == "resolved"
        assert final["postmortem_draft"] is not None


@pytest.mark.asyncio
async def test_replay_scenario_guard_escalated_incident(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_temp_store(tmp_path))

    cp_path = tmp_path / "cp_escalate.sqlite"
    config = {"configurable": {"thread_id": "INC-REPLAY-3"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        # max_cycles=0 forces the supervisor guard to escalate before risky remediation
        initial = _make_state("INC-REPLAY-3", "unknown-service", "P2", max_cycles=0)

        async for _ in graph.astream(initial, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["escalated"] is True
        assert final["remediation_outcome"] == "escalate"
        assert final["current_route"].next_worker == "escalate"
        assert final["escalation_pack"] is not None
        assert final["requires_postmortem_review"] is True
        assert final["postmortem_draft"] is not None
