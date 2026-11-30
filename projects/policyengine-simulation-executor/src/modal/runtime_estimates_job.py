"""One scheduled run of the runtime estimates app.

It reads the window's production runs, computes the whole table, and only
then replaces the stored table in one write. A run that fails at any point
before that write leaves the previous table in place, and a table with no
estimate is never written. Its operation record, with the outcome ``error``
when it fails, goes to the observability runtime's destinations; the
exception then propagates, so Modal marks the scheduled run failed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from policyengine_simulation_contract.runtime_estimates import (
    MINIMUM_RUNS_PER_ESTIMATE,
    RUNTIME_ESTIMATE_WINDOW,
)
from policyengine_simulation_observability.stages import (
    RUNTIME_ESTIMATES_STAGES,
    Stage,
)
from src.modal.runtime_estimate_statistics import compute_runtime_estimates

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.runtime_estimates import (
        RuntimeEstimateTable,
    )
    from src.modal.runtime_estimate_statistics import ProductionRun


class ProductionRunReader(Protocol):
    """Returns the production runs that ended in a window."""

    def __call__(
        self, *, window_start: datetime, window_end: datetime
    ) -> list[ProductionRun]:
        """Return one run per successful job that ended in the window."""
        ...


class NoRuntimeEstimatesError(RuntimeError):
    """No kind of run had enough runs: the query or the log is broken."""


def refresh_runtime_estimates(
    *,
    read_runs: ProductionRunReader,
    write_table: Callable[[RuntimeEstimateTable], None],
    runtime: ObservabilityRuntime,
    now: datetime,
) -> dict[str, object]:
    """Compute the table of the window ending at ``now`` and store it.

    Return a summary of the run: when it computed, how many runs it counted
    and skipped, and how many estimates it stored.
    """
    window_start = now - RUNTIME_ESTIMATE_WINDOW
    with runtime.operation(
        RUNTIME_ESTIMATES_STAGES.name(Stage.RUNTIME_ESTIMATES_COMPUTATION),
        attributes={
            "runtime_estimate_window_start": window_start.isoformat(),
            "runtime_estimate_window_end": now.isoformat(),
        },
    ):
        runs = read_runs(window_start=window_start, window_end=now)
        computation = compute_runtime_estimates(
            runs, computed_at=now, window_start=window_start, window_end=now
        )
        estimate_count = len(computation.table.estimates)
        runtime.set_context(
            runtime_estimate_run_count=computation.counted_run_count,
            runtime_estimate_skipped_run_count=computation.skipped_run_count,
            runtime_estimate_count=estimate_count,
        )
        if not estimate_count:
            msg = (
                f"No kind of run had {MINIMUM_RUNS_PER_ESTIMATE} runs among "
                f"{computation.counted_run_count} counted; the stored table is kept."
            )
            raise NoRuntimeEstimatesError(msg)
        write_table(computation.table)
    return {
        "computed_at": now.isoformat(),
        "run_count": computation.counted_run_count,
        "skipped_run_count": computation.skipped_run_count,
        "estimate_count": estimate_count,
    }
