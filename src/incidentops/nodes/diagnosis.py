"""Parallel diagnostic workers, result joining, and SLA checks."""

import asyncio
from typing import Any
from incidentops.config import settings
from incidentops.guards import build_evidence_item, make_audit_entry
from incidentops.state import IncidentState
from incidentops.tools.observability import (
    fetch_logs_tool,
    fetch_metrics_tool,
    fetch_recent_changes_tool,
)


async def parallel_diagnosis_node(state: IncidentState) -> dict[str, Any]:
    service = state["affected_service"]
    join_timeout = settings.diagnosis_join_timeout_seconds

    tasks = [
        asyncio.create_task(fetch_logs_tool(service)),
        asyncio.create_task(fetch_metrics_tool(service)),
        asyncio.create_task(fetch_recent_changes_tool(service)),
    ]

    done, pending = await asyncio.wait(tasks, timeout=join_timeout)
    join_status = "complete" if not pending else "partial_timeout"

    for p in pending:
        p.cancel()

    evidence_items = []
    worker_names = ["fetch_logs", "fetch_metrics", "fetch_recent_changes"]
    for idx, task in enumerate(tasks):
        if task in done and not task.cancelled() and task.exception() is None:
            evidence_items.append(task.result())
        else:
            evidence_items.append(
                build_evidence_item(
                    evidence_id=f"ev-join-timeout-{worker_names[idx]}",
                    source_tool=worker_names[idx],  # type: ignore[arg-type]
                    status="timeout",
                    summary=f"{worker_names[idx]} did not finish before diagnosis join timeout ({join_timeout}s).",
                    data={"service": service, "join_timeout_s": join_timeout},
                )
            )

    audit = make_audit_entry(
        node="parallel_diagnosis",
        actor="fixed_code",
        action="diagnosis_join_completed",
        details={
            "service": service,
            "join_status": join_status,
            "evidence_ids": [e.evidence_id for e in evidence_items],
        },
    )

    return {
        "evidence_log": evidence_items,
        "diagnosis_join_status": join_status,
        "audit_trail": [audit],
    }