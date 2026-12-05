"""Step execution: timeouts, retries and persistent run tracking.

Every orchestrator step goes through ``run_step`` so that each module invocation is
recorded in ``agent_runs`` with an honest status. A step that used a fallback must expose
``degraded_reason`` on its result and is recorded as DEGRADED, never SUCCESS.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

from eventos.database.repository import Repository
from eventos.models.booking import AgentRun, RunStatus

log = logging.getLogger("eventos.exec")

T = TypeVar("T")


class StepFailed(RuntimeError):
    def __init__(self, module: str, action: str, error: str):
        super().__init__(f"{module}.{action} failed: {error}")
        self.module = module
        self.action = action
        self.error = error


class UserInputError(ValueError):
    """Raised for problems the user can fix (missing info, unknown id). Not retried."""


async def _invoke(fn: Callable[[], Any]) -> Any:
    """Run sync callables in a worker thread; await coroutines (incl. ones a lambda returns)."""
    if inspect.iscoroutinefunction(fn):
        return await fn()
    result = await asyncio.to_thread(fn)
    if inspect.isawaitable(result):
        result = await result
    return result


async def run_step(
    repo: Repository,
    module: str,
    action: str,
    event_id: str | None,
    fn: Callable[[], Any],
    *,
    timeout_s: float = 60.0,
    retries: int = 0,
    backoff_s: float = 0.5,
) -> Any:
    attempts = 0
    started = time.perf_counter()
    last_error: str | None = None
    while attempts <= retries:
        attempts += 1
        try:
            result = await asyncio.wait_for(_invoke(fn), timeout=timeout_s)
        except UserInputError:
            raise
        except asyncio.TimeoutError:
            last_error = f"timed out after {timeout_s}s"
        except Exception as exc:  # noqa: BLE001 - recorded and re-raised as StepFailed
            last_error = f"{type(exc).__name__}: {exc}"
            log.exception("step %s.%s attempt %d failed", module, action, attempts)
        else:
            degraded = getattr(result, "degraded_reason", None)
            repo.record_run(
                AgentRun(
                    event_id=event_id,
                    module=module,
                    action=action,
                    status=RunStatus.DEGRADED if degraded else RunStatus.SUCCESS,
                    attempts=attempts,
                    duration_ms=int((time.perf_counter() - started) * 1000),
                    error=degraded,
                )
            )
            log.info(
                "step=%s.%s event=%s status=%s attempts=%d",
                module,
                action,
                event_id,
                "degraded" if degraded else "success",
                attempts,
            )
            return result
        if attempts <= retries:
            await asyncio.sleep(backoff_s * attempts)

    repo.record_run(
        AgentRun(
            event_id=event_id,
            module=module,
            action=action,
            status=RunStatus.FAILED,
            attempts=attempts,
            duration_ms=int((time.perf_counter() - started) * 1000),
            error=last_error,
        )
    )
    raise StepFailed(module, action, last_error or "unknown error")
