"""Runs parallel diagnostic workers and aggregates their evidence."""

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

    worker_names = [
        "fetch_logs",
        "fetch_metrics",
        "fetch_recent_changes",
    ]

    tasks = [
        asyncio.create_task(fetch_logs_tool(service)),
        asyncio.create_task(fetch_metrics_tool(service)),
        asyncio.create_task(fetch_recent_changes_tool(service)),
    ]

    # Wait for diagnostic workers up to the configured join timeout.
    done, pending = await asyncio.wait(
        tasks,
        timeout=join_timeout,
    )

    # Cancel unfinished workers and wait for their cancellation.
    for task in pending:
        task.cancel()

    if pending:
        await asyncio.gather(*pending, return_exceptions=True)

    # Collect successful results and convert failures/timeouts into evidence.
    evidence_items = []
    has_timeout = bool(pending)
    has_failure = False

    for idx, task in enumerate(tasks):
        worker = worker_names[idx]

        if task in pending or task.cancelled():
            evidence_items.append(
                build_evidence_item(
                    evidence_id=f"ev-timeout-{worker}",
                    source_tool=worker,
                    status="timeout",
                    summary=(
                        f"{worker} exceeded the diagnosis join timeout "
                        f"({join_timeout}s)."
                    ),
                    data={
                        "service": service,
                        "join_timeout_s": join_timeout,
                    },
                )
            )

        elif task.exception() is not None:
            error = task.exception()
            has_failure = True

            evidence_items.append(
                build_evidence_item(
                    evidence_id=f"ev-error-{worker}",
                    source_tool=worker,
                    status="error",
                    summary=f"{worker} failed with {type(error).__name__}.",
                    data={
                        "service": service,
                        "error_type": type(error).__name__,
                    },
                )
            )

        else:
            evidence_items.append(task.result())

    # Determine the overall diagnosis status from individual worker outcomes.
    if has_timeout:
        join_status = "partial_timeout"
    elif has_failure:
        join_status = "partial_failure"
    else:
        join_status = "complete"

    audit = make_audit_entry(
        node="parallel_diagnosis",
        actor="fixed_code",
        action="diagnosis_join_completed",
        details={
            "service": service,
            "join_status": join_status,
            "evidence_ids": [
                evidence.evidence_id for evidence in evidence_items
            ],
        },
    )

    return {
        "evidence_log": evidence_items,
        "diagnosis_join_status": join_status,
        "audit_trail": [audit],
    }
