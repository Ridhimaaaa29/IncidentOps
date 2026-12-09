"""Failure drills for timeouts, retries, limits, approvals, revert, and max_cycles."""

from datetime import datetime, timezone
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from incidentops.config import settings
from incidentops.graph import build_graph
from incidentops.guards import truncate_log_text
import incidentops.nodes.remediation as remediation_mod
from incidentops.rag.milvus_store import RunbookStore
from incidentops.state import IncidentState
from incidentops.tools.observability import fetch_logs_tool, fetch_metrics_tool


def _seed_store(tmp_path) -> RunbookStore:
    store = RunbookStore(db_path=str(tmp_path / "drill_milvus.db"))
    store.upsert_runbooks(
        [
            {
                "runbook_id": "RB-DB-001",
                "service": "checkout-service",
                "severity": "P1",
                "title": "Checkout DB Connection Pool Exhaustion",
                "content": "too many clients already pool_size=20 restart deployment",
            }
        ]
    )
    return store


def _make_drill_state(thread_id: str, *, max_cycles: int = 3) -> IncidentState:
    return {
        "incident_thread_id": thread_id,
        "alert_payload": {
            "alert_id": f"ALT-{thread_id}",
            "service": "checkout-service",
            "severity": "P1",
            "message": "DB pool exhaustion on checkout-service",
        },
        "started_at_iso": datetime.now(timezone.utc).isoformat(),
        "severity": "P1",
        "affected_service": "checkout-service",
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


def test_log_size_limit_truncates_oversized_payload():
    huge_log = "ERROR db_pool: connection refused\n" * 2000
    bounded, truncated, orig_bytes = truncate_log_text(huge_log, max_bytes=512)
    assert truncated is True
    assert orig_bytes > 512
    assert "TRUNCATED" in bounded


@pytest.mark.asyncio
async def test_tool_timeout_returns_timeout_evidence_without_hanging():
    ev = await fetch_logs_tool(
        "checkout-service",
        timeout_s=0.05,
        simulate_delay_s=0.3,
    )
    assert ev.status == "timeout"
    assert ev.source_tool == "fetch_logs"


@pytest.mark.asyncio
async def test_transient_429_retries_and_recovers():
    ev = await fetch_metrics_tool(
        "checkout-service",
        timeout_s=2.0,
        simulate_delay_s=0.01,
        simulate_fail_times=2,
    )
    assert ev.status == "ok"
    assert ev.data["attempts"] == 3


@pytest.mark.asyncio
async def test_approval_rejected_returns_continue_without_applying(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_store(tmp_path))

    cp_path = tmp_path / "cp_rejected.sqlite"
    config = {"configurable": {"thread_id": "INC-DRILL-REJECT"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        # max_cycles=1 so after rejection ('continue') supervisor escalates on next cycle
        initial = _make_drill_state("INC-DRILL-REJECT", max_cycles=1)

        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        resume_cmd = Command(
            resume={"decision": "rejected", "approver": "oncall-2", "comment": "Peak traffic, do not restart"}
        )
        async for _ in graph.astream(resume_cmd, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["approval_decision"].decision == "rejected"
        assert final["escalated"] is True
        actions = [e.action for e in final["audit_trail"]]
        assert "approval_rejected" in actions
        assert "applied_and_verified" not in actions


@pytest.mark.asyncio
async def test_approval_timeout_escalates_immediately(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_store(tmp_path))

    cp_path = tmp_path / "cp_timeout.sqlite"
    config = {"configurable": {"thread_id": "INC-DRILL-TIMEOUT"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        initial = _make_drill_state("INC-DRILL-TIMEOUT", max_cycles=3)

        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        resume_cmd = Command(
            resume={"decision": "timeout", "approver": "system", "comment": "No response within SLA"}
        )
        async for _ in graph.astream(resume_cmd, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["approval_decision"].decision == "timeout"
        assert final["remediation_outcome"] == "escalate"
        assert final["escalated"] is True
        assert final["escalation_pack"] is not None


@pytest.mark.asyncio
async def test_max_cycles_escalation_drill(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_store(tmp_path))

    cp_path = tmp_path / "cp_max_cycles.sqlite"
    config = {"configurable": {"thread_id": "INC-DRILL-MAXCYC"}}

    async def always_continue(*args, **kwargs):
        from incidentops.guards import build_evidence_item

        ev = build_evidence_item(
            evidence_id="ev-verify-continue",
            source_tool="verify_metrics",
            status="ok",
            summary="Metrics still degraded; continuing.",
        )
        return ev, "continue"

    monkeypatch.setattr(remediation_mod, "apply_and_verify", always_continue)

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        initial = _make_drill_state("INC-DRILL-MAXCYC", max_cycles=1)

        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        resume_cmd = Command(resume={"decision": "approved", "approver": "oncall-1", "comment": "Try once"})
        async for _ in graph.astream(resume_cmd, config=config, stream_mode="updates"):
            pass

        final = (await graph.aget_state(config)).values
        assert final["remediation_cycle"] == 1
        assert final["escalated"] is True
        assert final["current_route"].next_worker == "escalate"
        assert final["escalation_pack"] is not None


@pytest.mark.asyncio
async def test_revert_path_executes_and_audits_revert_command(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "groq_api_key", "")
    monkeypatch.setattr(remediation_mod, "_store", _seed_store(tmp_path))

    calls = {"n": 0}

    async def revert_then_resolve(proposal, *, service, approved, remediation_cycle, max_cycles, force_outcome=None):
        from incidentops.guards import build_evidence_item

        calls["n"] += 1
        outcome = "revert" if calls["n"] == 1 else "resolved"
        ev = build_evidence_item(
            evidence_id=f"ev-verify-c{remediation_cycle}",
            source_tool="verify_metrics",
            status="ok",
            summary=f"Verification outcome='{outcome}'",
        )
        return ev, outcome

    monkeypatch.setattr(remediation_mod, "apply_and_verify", revert_then_resolve)

    cp_path = tmp_path / "cp_revert.sqlite"
    config = {"configurable": {"thread_id": "INC-DRILL-REVERT"}}

    async with AsyncSqliteSaver.from_conn_string(str(cp_path)) as checkpointer:
        graph = build_graph(checkpointer)
        initial = _make_drill_state("INC-DRILL-REVERT", max_cycles=3)

        # Cycle 1 interrupt
        events = [ev async for ev in graph.astream(initial, config=config, stream_mode="updates")]
        assert any("__interrupt__" in ev for ev in events)

        # Approve cycle 1 -> triggers revert -> routes back to supervisor -> cycle 2 interrupt
        events2 = [
            ev
            async for ev in graph.astream(
                Command(resume={"decision": "approved", "approver": "oncall-1", "comment": "Apply cycle 1"}),
                config=config,
                stream_mode="updates",
            )
        ]
        assert any("__interrupt__" in ev for ev in events2)

        # Approve cycle 2 -> resolves
        async for _ in graph.astream(
            Command(resume={"decision": "approved", "approver": "oncall-1", "comment": "Apply cycle 2"}),
            config=config,
            stream_mode="updates",
        ):
            pass

        final = (await graph.aget_state(config)).values
        assert final["remediation_outcome"] == "resolved"
        assert final["remediation_cycle"] == 2
        assert any(e.data.get("reverted") is True for e in final["evidence_log"])
        assert any(e.action == "executed_revert" for e in final["audit_trail"])
