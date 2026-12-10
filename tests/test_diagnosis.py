
"""Tests for parallel diagnosis execution and result handling."""

import asyncio

import pytest

import incidentops.nodes.diagnosis as diagnosis_mod
from incidentops.config import settings
from incidentops.guards import build_evidence_item


def _make_evidence(worker: str):
    return build_evidence_item(
        evidence_id=f"ev-{worker}",
        source_tool=worker,
        status="ok",
        summary=f"{worker} completed successfully.",
    )


@pytest.mark.asyncio
async def test_parallel_diagnosis_all_workers_succeed(monkeypatch):
    async def success(service):
        return _make_evidence("fetch_logs")

    async def metrics_success(service):
        return _make_evidence("fetch_metrics")

    async def changes_success(service):
        return _make_evidence("fetch_recent_changes")

    monkeypatch.setattr(diagnosis_mod, "fetch_logs_tool", success)
    monkeypatch.setattr(diagnosis_mod, "fetch_metrics_tool", metrics_success)
    monkeypatch.setattr(diagnosis_mod, "fetch_recent_changes_tool", changes_success)

    result = await diagnosis_mod.parallel_diagnosis_node(
        {"affected_service": "checkout-service"}
    )

    assert result["diagnosis_join_status"] == "complete"
    assert len(result["evidence_log"]) == 3
    assert all(e.status == "ok" for e in result["evidence_log"])


@pytest.mark.asyncio
async def test_parallel_diagnosis_records_worker_exception(monkeypatch):
    async def failing_worker(service):
        raise RuntimeError("Simulated metrics failure")

    async def logs_success(service):
        return _make_evidence("fetch_logs")

    async def changes_success(service):
        return _make_evidence("fetch_recent_changes")

    monkeypatch.setattr(diagnosis_mod, "fetch_logs_tool", logs_success)
    monkeypatch.setattr(diagnosis_mod, "fetch_metrics_tool", failing_worker)
    monkeypatch.setattr(diagnosis_mod, "fetch_recent_changes_tool", changes_success)

    result = await diagnosis_mod.parallel_diagnosis_node(
        {"affected_service": "checkout-service"}
    )

    assert result["diagnosis_join_status"] == "partial_failure"

    metrics_evidence = next(
        e for e in result["evidence_log"]
        if e.source_tool == "fetch_metrics"
    )

    assert metrics_evidence.status == "error"
    assert metrics_evidence.data["error_type"] == "RuntimeError"


@pytest.mark.asyncio
async def test_parallel_diagnosis_records_worker_timeout(monkeypatch):
    monkeypatch.setattr(
        settings,
        "diagnosis_join_timeout_seconds",
        0.05,
    )

    async def slow_worker(service):
        await asyncio.sleep(0.2)
        return _make_evidence("fetch_logs")

    async def metrics_success(service):
        return _make_evidence("fetch_metrics")

    async def changes_success(service):
        return _make_evidence("fetch_recent_changes")

    monkeypatch.setattr(diagnosis_mod, "fetch_logs_tool", slow_worker)
    monkeypatch.setattr(diagnosis_mod, "fetch_metrics_tool", metrics_success)
    monkeypatch.setattr(diagnosis_mod, "fetch_recent_changes_tool", changes_success)

    result = await diagnosis_mod.parallel_diagnosis_node(
        {"affected_service": "checkout-service"}
    )

    assert result["diagnosis_join_status"] == "partial_timeout"

    logs_evidence = next(
        e for e in result["evidence_log"]
        if e.source_tool == "fetch_logs"
    )

    assert logs_evidence.status == "timeout"


@pytest.mark.asyncio
async def test_parallel_diagnosis_records_timeout_and_failure_separately(monkeypatch):
    monkeypatch.setattr(
        settings,
        "diagnosis_join_timeout_seconds",
        0.05,
    )

    async def failing_worker(service):
        raise RuntimeError("Simulated logs failure")

    async def slow_worker(service):
        await asyncio.sleep(0.2)
        return _make_evidence("fetch_metrics")

    async def changes_success(service):
        return _make_evidence("fetch_recent_changes")

    monkeypatch.setattr(diagnosis_mod, "fetch_logs_tool", failing_worker)
    monkeypatch.setattr(diagnosis_mod, "fetch_metrics_tool", slow_worker)
    monkeypatch.setattr(diagnosis_mod, "fetch_recent_changes_tool", changes_success)

    result = await diagnosis_mod.parallel_diagnosis_node(
        {"affected_service": "checkout-service"}
    )

    assert result["diagnosis_join_status"] == "partial_timeout"

    evidence_by_tool = {
        e.source_tool: e for e in result["evidence_log"]
    }

    assert evidence_by_tool["fetch_logs"].status == "error"
    assert evidence_by_tool["fetch_metrics"].status == "timeout"
    assert evidence_by_tool["fetch_recent_changes"].status == "ok"
