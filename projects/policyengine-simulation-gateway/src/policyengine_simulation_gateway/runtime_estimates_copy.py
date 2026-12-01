"""The gateway's in-memory copy of the runtime estimate table.

The scheduled estimates app stores one table per Modal environment (see
``policyengine_simulation_contract.runtime_estimates``). The gateway reads
it when it submits an annual job, to choose the job's progress plan
(``policyengine_simulation_contract.job_progress_plan``); status polls never
read it. Each container reads the table at most once every
``TABLE_REFRESH_INTERVAL`` and keeps it in memory.

A failed or malformed read never fails a submission: it logs a warning, and
the container has no table until its next read, so new jobs get their run
type's default plan. A table older than
``RUNTIME_ESTIMATE_TABLE_MAXIMUM_AGE`` counts as missing.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING

from policyengine_simulation_contract.runtime_estimates_state import (
    get_runtime_estimate_table,
)
from policyengine_simulation_observability.stages import ANNUAL_IMPACT_STAGES, Stage

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.runtime_estimates import (
        RuntimeEstimateTable,
    )

logger = logging.getLogger(__name__)

TABLE_REFRESH_INTERVAL = timedelta(minutes=10)


class RuntimeEstimateTableCopy:
    """One container's copy of the runtime estimate table."""

    def __init__(
        self,
        *,
        read: Callable[[], RuntimeEstimateTable | None] = get_runtime_estimate_table,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Read the table with ``read``, timing refreshes by ``clock`` in seconds."""
        self._read = read
        self._clock = clock
        self._table: RuntimeEstimateTable | None = None
        self._read_at: float | None = None

    def current(
        self, *, now: datetime, runtime: ObservabilityRuntime
    ) -> RuntimeEstimateTable | None:
        """Return the table if it is recent enough at ``now``, reading it when due."""
        read_started = self._clock()
        refresh_due = self._read_at is None or (
            read_started - self._read_at >= TABLE_REFRESH_INTERVAL.total_seconds()
        )
        if refresh_due:
            self._read_at = read_started
            try:
                with runtime.span(
                    ANNUAL_IMPACT_STAGES.name(Stage.MODAL_RUNTIME_ESTIMATES_READ)
                ):
                    self._table = self._read()
            except Exception as exc:  # noqa: BLE001  # estimates are optional: new jobs get the default plan
                logger.warning("Runtime estimates unavailable: %s", type(exc).__name__)
                self._table = None
        table = self._table
        if table is None or not table.is_current(now=now):
            return None
        return table


# The copy every annual job submission in this container reads.
RUNTIME_ESTIMATE_TABLE = RuntimeEstimateTableCopy()
