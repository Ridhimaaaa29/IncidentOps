"""Async log, metric, and recent-change observation tools."""

import asyncio
from typing import Any
from incidentops.config import settings
from incidentops.guards import (
    build_evidence_item,
    run_with_timeout_and_retry,
    truncate_log_text,
)
from incidentops.schemas import EvidenceItem

SAMPLE_FIXTURES: dict[str, dict[str, Any]] = {
    "checkout-service": {
        "logs": "\n".join(
            [
                f"2026-12-09T01:0{i % 6}:12Z ERROR checkout-service db_pool: FATAL: sorry, too many clients already (pool_size=20, active=20)"
                for i in range(60)
            ]
        ),
        "metrics": {
            "http_5xx_rate_pct": 14.2,
            "p99_latency_ms": 2450,
            "db_pool_wait_ms": 820,
            "active_db_connections": 20,
            "max_db_connections": 20,
        },
        "changes": [
            {
                "change_id": "CHG-8841",
                "type": "deployment",
                "actor": "deploy-bot",
                "minutes_ago": 18,
                "summary": "checkout-service v2.14.0 rolled out with max_pool_connections=20",
            }
        ],
    },
    "api-gateway": {
        "logs": "\n".join(
            [
                f"2026-12-09T01:0{i % 6}:40Z WARN api-gateway upstream_timeout: 502 Bad Gateway from checkout-service"
                for i in range(40)
            ]
        ),
        "metrics": {
            "http_5xx_rate_pct": 8.6,
            "gateway_502_rate_pct": 7.9,
            "p99_latency_ms": 1180,
        },
        "changes": [
            {
                "change_id": "CHG-8845",
                "type": "config_push",
                "actor": "ci-pipeline",
                "minutes_ago": 9,
                "summary": "Updated route timeout and canary weight to 50% on api-gateway",
            }
        ],
    },
}


async def fetch_logs_tool(
    service: str,
    *,
    lookback_minutes: int = 15,
    max_bytes: int | None = None,
    timeout_s: float | None = None,
    fixture_override: str | None = None,
    simulate_delay_s: float = 0.05,
    simulate_fail_times: int = 0,
) -> EvidenceItem:
    attempt_counter = {"n": 0}

    async def _call() -> tuple[str, bool, int]:
        attempt_counter["n"] += 1
        if simulate_delay_s > 0:
            await asyncio.sleep(simulate_delay_s)
        if attempt_counter["n"] <= simulate_fail_times:
            raise RuntimeError("503 Service Unavailable from log aggregator")

        raw_logs = (
            fixture_override
            if fixture_override is not None
            else SAMPLE_FIXTURES.get(service, {}).get(
                "logs", f"2026-12-09T01:00:00Z INFO {service}: no error lines in window"
            )
        )
        bounded_text, was_truncated, byte_size = truncate_log_text(raw_logs, max_bytes=max_bytes)
        return bounded_text, was_truncated, byte_size

    res, status, attempts = await run_with_timeout_and_retry(
        _call,
        timeout_s=timeout_s or settings.tool_timeout_seconds,
        max_retries=settings.tool_max_retries,
    )

    if res is None:
        return build_evidence_item(
            evidence_id=f"ev-logs-{service}-{attempts}",
            source_tool="fetch_logs",
            status=status,
            summary=f"Logs fetch failed ({status}) for {service} after {attempts} attempt(s).",
            data={"service": service, "lookback_minutes": lookback_minutes, "attempts": attempts},
        )

    bounded_text, was_truncated, byte_size = res
    return build_evidence_item(
        evidence_id=f"ev-logs-{service}-{attempts}",
        source_tool="fetch_logs",
        status="ok",
        summary=f"Collected logs for {service} (last {lookback_minutes}m, {byte_size} bytes, truncated={was_truncated}).",
        data={
            "service": service,
            "lookback_minutes": lookback_minutes,
            "attempts": attempts,
            "logs": bounded_text,
        },
        truncated=was_truncated,
        byte_size=byte_size,
    )


async def fetch_metrics_tool(
    service: str,
    *,
    window_minutes: int = 15,
    timeout_s: float | None = None,
    simulate_delay_s: float = 0.05,
    simulate_fail_times: int = 0,
) -> EvidenceItem:
    attempt_counter = {"n": 0}

    async def _call() -> dict[str, Any]:
        attempt_counter["n"] += 1
        if simulate_delay_s > 0:
            await asyncio.sleep(simulate_delay_s)
        if attempt_counter["n"] <= simulate_fail_times:
            raise RuntimeError("429 rate limit exceeded on metrics API")

        return SAMPLE_FIXTURES.get(service, {}).get(
            "metrics",
            {"http_5xx_rate_pct": 0.2, "p99_latency_ms": 140},
        )

    res, status, attempts = await run_with_timeout_and_retry(
        _call,
        timeout_s=timeout_s or settings.tool_timeout_seconds,
        max_retries=settings.tool_max_retries,
    )

    if res is None:
        return build_evidence_item(
            evidence_id=f"ev-metrics-{service}-{attempts}",
            source_tool="fetch_metrics",
            status=status,
            summary=f"Metrics fetch failed ({status}) for {service} after {attempts} attempt(s).",
            data={"service": service, "window_minutes": window_minutes, "attempts": attempts},
        )

    return build_evidence_item(
        evidence_id=f"ev-metrics-{service}-{attempts}",
        source_tool="fetch_metrics",
        status="ok",
        summary=f"Fetched metrics snapshot for {service}: {res}",
        data={"service": service, "window_minutes": window_minutes, "attempts": attempts, "metrics": res},
    )


async def fetch_recent_changes_tool(
    service: str,
    *,
    lookback_hours: int = 24,
    timeout_s: float | None = None,
    simulate_delay_s: float = 0.05,
    simulate_fail_times: int = 0,
) -> EvidenceItem:
    attempt_counter = {"n": 0}

    async def _call() -> list[dict[str, Any]]:
        attempt_counter["n"] += 1
        if simulate_delay_s > 0:
            await asyncio.sleep(simulate_delay_s)
        if attempt_counter["n"] <= simulate_fail_times:
            raise RuntimeError("502 Bad Gateway from deployment history service")

        return SAMPLE_FIXTURES.get(service, {}).get(
            "changes",
            [{"change_id": "CHG-NONE", "summary": f"No recent changes for {service}"}],
        )

    res, status, attempts = await run_with_timeout_and_retry(
        _call,
        timeout_s=timeout_s or settings.tool_timeout_seconds,
        max_retries=settings.tool_max_retries,
    )

    if res is None:
        return build_evidence_item(
            evidence_id=f"ev-changes-{service}-{attempts}",
            source_tool="fetch_recent_changes",
            status=status,
            summary=f"Recent changes fetch failed ({status}) for {service} after {attempts} attempt(s).",
            data={"service": service, "lookback_hours": lookback_hours, "attempts": attempts},
        )

    return build_evidence_item(
        evidence_id=f"ev-changes-{service}-{attempts}",
        source_tool="fetch_recent_changes",
        status="ok",
        summary=f"Fetched {len(res)} recent change(s) for {service}.",
        data={"service": service, "lookback_hours": lookback_hours, "attempts": attempts, "changes": res},
    )