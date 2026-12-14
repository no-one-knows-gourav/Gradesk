"""Job type -> handler registry.

A handler receives the claimed job row and a Database; it must open its own
transactions with ``RequestContext.system(job["institution_id"])`` so RLS
scopes every query to the job's college. Raise ``PermanentJobError`` for
failures that retrying cannot fix (bad payload, missing entity).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from bluescholar.core.db import Database

Handler = Callable[[dict[str, Any], Database], Awaitable[None]]

_HANDLERS: dict[str, Handler] = {}


class PermanentJobError(Exception):
    """Do not retry this job."""


def job(job_type: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        if job_type in _HANDLERS:
            raise ValueError(f"duplicate handler for {job_type}")
        _HANDLERS[job_type] = fn
        return fn

    return register


def handler_for(job_type: str) -> Handler | None:
    return _HANDLERS.get(job_type)


def registered_types() -> list[str]:
    return sorted(_HANDLERS)
