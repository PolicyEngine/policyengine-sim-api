"""A budget window's years, started and finished by their coordinators.

A budget window's years are report runs naming its budget-window run. The
simulation service creates every year and starts the first ones. A year's
coordinator call marks the window running and advances it before it claims
its year, and advances it again once the year has ended. Each advance starts
the earliest waiting years in the call's own Modal application, so that at
most ``BUDGET_WINDOW_MAX_RUNNING_YEARS`` are under way, or marks the window
failed or succeeded (see ``BudgetWindowStore``). The advance before the
claim starts the years the simulation service left waiting, when Modal
didn't confirm their calls within its wait, without waiting for a year to
end.

A failed window write never changes the year's own outcome: it is logged,
without the error's text, and the stuck-run sweep finishes a window that
no year advances any more. A pre-emption or cancellation propagates, as
everywhere in the coordinator.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib import import_module
from typing import TYPE_CHECKING, Any, Protocol

from policyengine_simulation_contract.stage12_execution import (
    ReportExecutionInput,
    Stage12InvocationContext,
    year_calculation,
)

from .operation_records import report_run_named_by

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from uuid import UUID

    from policyengine_stage12_persistence import (
        WindowAdvance,
        YearStarter,
        YearToStart,
    )

logger = logging.getLogger(__name__)

# The v2 application's coordinator function.
COORDINATOR_FUNCTION_NAME = "coordinate_report"


class YearWindowWriter(Protocol):
    """A coordinator's budget-window writes; ``BudgetWindowStore`` implements them."""

    def window_of_year(self, report_run_id: UUID) -> UUID | None:
        """Return the budget-window run a report run is a year of, if any."""
        ...

    def start_window(self, report_run_id: UUID, *, started_at: datetime) -> bool:
        """Mark the window of a claimed year running; return whether it changed."""
        ...

    def advance_window(
        self,
        window_run_id: UUID,
        *,
        now: datetime,
        start_year: YearStarter | None = None,
    ) -> WindowAdvance:
        """Finish the window from its years, else start its waiting years."""
        ...


@dataclass(frozen=True)
class ModalYearStarter:
    """Starts a year's coordinator call in this coordinator's Modal application.

    Every year of a window runs on the same .py version, so the next year's
    coordinator is this application's ``coordinate_report``. Its input is
    derived from this coordinator's own ``payload`` and ``context``: only the
    year, its runs, its artifact prefix and its call's creation time differ.
    They are checked only when a year is started, so a malformed input fails
    that start, as Modal refusing the call would.
    """

    payload: Mapping[str, Any]
    context: Mapping[str, Any]
    observability_context: dict[str, Any] | None = None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def __call__(self, year_to_start: YearToStart, /) -> str:
        """Spawn the year's coordinator call and return its Modal call ID.

        Raises ValueError when the coordinator's own input is malformed.
        """
        context = Stage12InvocationContext.model_validate(self.context)
        year_report, year_context = year_calculation(
            ReportExecutionInput.model_validate(self.payload),
            context,
            year=year_to_start.year,
            run_ids=year_to_start.run_ids,
            created_at=self.clock(),
        )
        modal: Any = import_module("modal")
        function = modal.Function.from_name(
            context.modal_application,
            COORDINATOR_FUNCTION_NAME,
            environment_name=context.modal_environment,
        )
        call = function.spawn(
            year_report.model_dump(mode="json"),
            year_context.model_dump(mode="json"),
            observability_context=self.observability_context,
        )
        return call.object_id


def coordinate_window_year[CoordinatorResult](
    coordinate: Callable[[], CoordinatorResult],
    *,
    payload: Mapping[str, Any],
    context: Mapping[str, Any],
    windows: Callable[[], YearWindowWriter],
    observability_context: Callable[[], dict[str, Any] | None],
) -> CoordinatorResult:
    """Run one coordinator call, starting and advancing its year's window.

    A call naming a report run looks its window up once. A window's year
    marks the window running and advances it before ``coordinate`` runs,
    and advances it again once ``coordinate`` returns, raises or is
    cancelled; each advance starts waiting years in this application. A
    pre-emption skips the second advance: Modal runs the call again, and
    the restarted call advances when it begins and when it ends, even when
    it finds its year already finished. Advancing more than once is safe,
    because an advance starts only waiting years and never more than
    ``BUDGET_WINDOW_MAX_RUNNING_YEARS`` under way. A year whose own call
    was never recorded (Modal accepted it after the simulation service
    stopped waiting, or the advance that started it couldn't be written)
    still counts as waiting, so an advance before its claim, this call's or
    another year's, may start it again and record the new call: this call's
    claim is then refused and it returns ``deduplicated``, while the new
    call calculates the year. A report run outside any window, a call
    naming no report run, or a store that cannot be built makes no window
    writes. When the lookup itself fails, nothing is marked
    or advanced before ``coordinate`` runs, and the window is looked up
    again once the year ends.
    """
    report_run_id = report_run_named_by(context)
    window_store = None if report_run_id is None else _built(windows)
    if report_run_id is None or window_store is None:
        return coordinate()
    lookup = _window_lookup(window_store, report_run_id)
    if lookup.read and lookup.window_run_id is None:
        return coordinate()
    if lookup.read:
        start_window_of_year(window_store, report_run_id)
        _advance_window(
            window_store, report_run_id, lookup, payload, context, observability_context
        )
    try:
        result = coordinate()
    except KeyboardInterrupt:
        raise
    except BaseException:
        _advance_window(
            window_store, report_run_id, lookup, payload, context, observability_context
        )
        raise
    _advance_window(
        window_store, report_run_id, lookup, payload, context, observability_context
    )
    return result


@dataclass(frozen=True)
class _WindowLookup:
    """Whether a year's window was read, and the window it names, if any."""

    read: bool
    window_run_id: UUID | None = None


def _window_lookup(windows: YearWindowWriter, report_run_id: UUID) -> _WindowLookup:
    """Look the report run's window up; log a failure and say it wasn't read."""
    try:
        return _WindowLookup(
            read=True, window_run_id=windows.window_of_year(report_run_id)
        )
    except Exception as error:  # noqa: BLE001  # the year runs whether or not its window can be read
        _log_failed_write("read the budget window of", report_run_id, error)
        return _WindowLookup(read=False)


def _advance_window(  # noqa: PLR0913  # the store, the year, its window and the call's inputs
    windows: YearWindowWriter,
    report_run_id: UUID,
    lookup: _WindowLookup,
    payload: Mapping[str, Any],
    context: Mapping[str, Any],
    observability_context: Callable[[], dict[str, Any] | None],
) -> None:
    """Advance the window of this call's year, starting years in this application."""
    advance_window_of_year(
        windows,
        report_run_id,
        start_year=ModalYearStarter(
            payload=payload,
            context=context,
            observability_context=_captured(observability_context),
        ),
        window_run_id=lookup.window_run_id,
    )


def _captured(
    observability_context: Callable[[], dict[str, Any] | None],
) -> dict[str, Any] | None:
    """Capture the call's observability context for the next years, or None."""
    try:
        return observability_context()
    except Exception as error:  # noqa: BLE001  # the next years start without a trace link
        logger.warning(
            "Could not capture the observability context for a budget window's "
            "next years (%s)",
            type(error).__name__,
        )
        return None


def _built(windows: Callable[[], YearWindowWriter]) -> YearWindowWriter | None:
    """Build the window store, or log why it can't be built and return None."""
    try:
        return windows()
    except Exception as error:  # noqa: BLE001  # the year runs whether or not its window can be recorded
        logger.warning(
            "Could not open the budget-window store (%s)", type(error).__name__
        )
        return None


def start_window_of_year(
    windows: YearWindowWriter,
    report_run_id: UUID,
    *,
    now: datetime | None = None,
) -> None:
    """Mark the window of a year this call is about to claim running; never raise.

    A report run that is no window's year changes nothing.
    """
    try:
        windows.start_window(report_run_id, started_at=now or datetime.now(UTC))
    except Exception as error:  # noqa: BLE001  # the year runs whether or not its window records the start
        _log_failed_write("mark the budget window of", report_run_id, error)


def advance_window_of_year(
    windows: YearWindowWriter,
    report_run_id: UUID,
    *,
    start_year: YearStarter,
    now: datetime | None = None,
    window_run_id: UUID | None = None,
) -> WindowAdvance | None:
    """Advance the window of a year whose coordinator began or ended; never raise.

    ``window_run_id`` is the year's window when the caller has read it;
    otherwise it is looked up. Returns what the advance did, or None when
    the report run is no window's year or the advance failed.
    """
    try:
        if window_run_id is None:
            window_run_id = windows.window_of_year(report_run_id)
        if window_run_id is None:
            return None
        advance = windows.advance_window(
            window_run_id, now=now or datetime.now(UTC), start_year=start_year
        )
    except Exception as error:  # noqa: BLE001  # the year's outcome stands whether or not its window advances
        _log_failed_write("advance the budget window of", report_run_id, error)
        return None
    if advance.started_years or advance.changed:
        logger.info(
            "Budget-window run %s is %s, advanced by report run %s; started years %s",
            window_run_id,
            advance.status.value,
            report_run_id,
            list(advance.started_years),
        )
    return advance


def _log_failed_write(action: str, report_run_id: UUID, error: Exception) -> None:
    # The error's text may hold connection details, so only its type is logged.
    logger.warning(
        "Could not %s report run %s (%s)",
        action,
        report_run_id,
        type(error).__name__,
    )
