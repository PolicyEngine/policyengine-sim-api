"""Coordination of a Stage 12 report's baseline and reform simulations.

coordinate_report runs one report. Its call names the report's report run,
and ``report_run_coordination`` runs it on API v2's run tables. This module
re-exports the coordinator's public names.
"""

from __future__ import annotations

from typing import Any

from policyengine_simulation_contract.stage12_execution import (
    Stage12InvocationContext,
)

from policyengine_simulation_executor.stage12_timeouts import (
    SIMULATION_WAIT_TIMEOUT_SECONDS,
)

from .child_wait import (
    SIMULATION_POLL_BACKOFF_FACTOR,
    SIMULATION_POLL_INITIAL_SECONDS,
    SIMULATION_POLL_MAX_SECONDS,
)
from .coordination_core import CoordinatorDependencies, CoordinatorInvocation
from .failures import SIMULATION_CANCELLED_ERROR_CODE
from .report_run_coordination import coordinate_report_run

__all__ = [
    "SIMULATION_CANCELLED_ERROR_CODE",
    "SIMULATION_POLL_BACKOFF_FACTOR",
    "SIMULATION_POLL_INITIAL_SECONDS",
    "SIMULATION_POLL_MAX_SECONDS",
    "SIMULATION_WAIT_TIMEOUT_SECONDS",
    "CoordinatorDependencies",
    "CoordinatorInvocation",
    "coordinate_report",
]


def coordinate_report(
    payload: object,
    context_payload: object,
    *,
    invocation: CoordinatorInvocation,
    dependencies: CoordinatorDependencies | None = None,
) -> dict[str, Any]:
    """Run one Stage 12 report end to end; return its outcome.

    The call's context names the report's report run:
    ``coordinate_report_run`` claims and records that run on the run tables
    alone. A context that names a simulation run or a cliff result, or no
    report run, raises ``ValueError`` before anything is read or written.
    """
    dependencies = dependencies or CoordinatorDependencies()
    context = Stage12InvocationContext.model_validate(context_payload)
    if context.simulation_run_id is not None or context.cliff_result_id is not None:
        msg = (
            "a coordinator's call names a report run, not a simulation run or "
            "a cliff result"
        )
        raise ValueError(msg)
    if context.report_run is None:
        msg = "a coordinator's call names its report run"
        raise ValueError(msg)
    return coordinate_report_run(
        payload, context, invocation=invocation, dependencies=dependencies
    )
