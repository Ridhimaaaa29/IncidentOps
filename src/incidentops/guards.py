"""Timeout, retry, payload-size, routing, and risk guard interfaces."""

import asyncio
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine, TypeVar
from incidentops.config import settings
from incidentops.schemas import (
    ActionType,
    AuditEntry,
    EvidenceItem,
    SupervisorRoute,
)

T = TypeVar("T")

RISKY_ACTIONS: set[ActionType] = {"restart", "rollback", "scale_down"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def make_audit_entry(
    node: str,
    actor: str,
    action: str,
    details: dict[str, Any] | None = None,
) -> AuditEntry:
    return AuditEntry(
        node=node,
        actor=actor,  # type: ignore[arg-type]
        action=action,
        details=details or {},
    )


def truncate_log_text(text: str, max_bytes: int | None = None) -> tuple[str, bool, int]:
    """Enforces strict byte limit on log payloads so noisy logs never blow context."""
    limit = max_bytes if max_bytes is not None else settings.log_max_bytes
    raw_bytes = text.encode("utf-8", errors="replace")
    total_size = len(raw_bytes)
    if total_size <= limit:
        return text, False, total_size

    trimmed = raw_bytes[:limit].decode("utf-8", errors="ignore")
    marker = f"\n...[TRUNCATED: {total_size} bytes > {limit} byte limit]..."
    return trimmed + marker, True, total_size


def is_risky_action(action_type: ActionType) -> bool:
    """Fixed-code gate: restart, rollback, and scale_down always require human approval."""
    return action_type in RISKY_ACTIONS


def apply_repeat_route_guard(
    proposed_route: SupervisorRoute,
    route_history: list[str],
    has_hypotheses: bool,
    remediation_cycle: int,
    max_cycles: int,
) -> tuple[SupervisorRoute, str | None]:
    """
    Prevents supervisor from endlessly repeating the same worker without progress.
    Returns (effective_route, guard_trip_reason_if_any).
    """
    last_worker = route_history[-1] if route_history else None

    # Block re-running parallel_diagnosis if we already have hypotheses or already ran once
    if proposed_route.next_worker == "parallel_diagnosis" and last_worker == "parallel_diagnosis":
        if has_hypotheses:
            return (
                SupervisorRoute(
                    next_worker="remediation",
                    reason="Guard override: diagnosis and hypotheses already exist; moving to remediation.",
                ),
                "repeat_diagnosis_after_hypotheses",
            )
        return (
            SupervisorRoute(
                next_worker="hypothesis_ranker",
                reason="Guard override: prevented repeated parallel_diagnosis; ranking gathered evidence.",
            ),
            "repeat_parallel_diagnosis",
        )

    # Guard against exceeding max remediation cycles
    if proposed_route.next_worker == "remediation" and remediation_cycle >= max_cycles:
        return (
            SupervisorRoute(
                next_worker="escalate",
                reason=f"Guard override: remediation cycles ({remediation_cycle}) reached max_cycles ({max_cycles}).",
            ),
            "max_remediation_cycles_exceeded",
        )

    # Guard against repeating non-loop workers back-to-back
    if proposed_route.next_worker == last_worker and proposed_route.next_worker in {
        "hypothesis_ranker",
        "postmortem",
        "escalate",
    }:
        return (
            SupervisorRoute(
                next_worker="escalate",
                reason=f"Guard trip: repeated route to '{last_worker}' detected; escalating to human.",
            ),
            f"repeat_route_{last_worker}",
        )

    return proposed_route, None


def _is_retryable_exception(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, ConnectionError, OSError)):
        return True
    msg = str(exc).lower()
    return any(code in msg for code in ("429", "502", "503", "504", "rate limit", "temporarily unavailable"))


async def run_with_timeout_and_retry(
    coro_factory: Callable[[], Coroutine[Any, Any, T]],
    *,
    timeout_s: float | None = None,
    max_retries: int | None = None,
    backoff_base_s: float = 0.5,
) -> tuple[T | None, str, int]:
    """
    Executes an async tool coroutine with per-attempt timeout and bounded retries.
    Returns: (result_or_none, status_str, attempts_used)
    """
    per_call_timeout = timeout_s if timeout_s is not None else settings.tool_timeout_seconds
    retries = max_retries if max_retries is not None else settings.tool_max_retries

    attempts = 0
    last_status = "error"

    for attempt in range(retries + 1):
        attempts = attempt + 1
        try:
            res = await asyncio.wait_for(coro_factory(), timeout=per_call_timeout)
            return res, "ok", attempts
        except (TimeoutError, asyncio.TimeoutError):
            last_status = "timeout"
        except Exception as exc:
            last_status = "error"
            if not _is_retryable_exception(exc):
                break

        if attempt < retries:
            await asyncio.sleep(backoff_base_s * (2**attempt))

    return None, last_status, attempts


def build_evidence_item(
    *,
    evidence_id: str,
    source_tool: EvidenceItem.model_fields["source_tool"].annotation,  # type: ignore[valid-type]
    status: str,
    summary: str,
    data: dict[str, Any] | None = None,
    truncated: bool = False,
    byte_size: int = 0,
) -> EvidenceItem:
    return EvidenceItem(
        evidence_id=evidence_id,
        source_tool=source_tool,  # type: ignore[arg-type]
        status="truncated" if (truncated and status == "ok") else status,  # type: ignore[arg-type]
        summary=summary,
        data=data or {},
        truncated=truncated,
        byte_size=byte_size,
    )