"""Independent Modal orchestration for one API v2 segmented simulation."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import modal
from policyengine_simulation_contract.simulation_worker_classes import (
    SEGMENT_WORKER_METHOD_BY_COUNTRY,
)
from policyengine_simulation_observability.stages import (
    V2_SIMULATION_STAGES,
    Stage,
)

from policyengine_simulation_executor.simulation_runtime import _country_module

from .failure_recording import FailureSite, report_failure
from .failures import RunCancelledError, RunExecutionError
from .partition import segment_dataset_kind, segment_region_groups_for_model
from .segmentation import build_segment_inputs, merge_segment_results
from .worker_lookup import deployed_worker

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import ModuleType
    from uuid import UUID

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )

    from .simulation import SimulationCalculation

logger = logging.getLogger(__name__)

POLL_INTERVAL_INITIAL_SECONDS = 0.5
POLL_INTERVAL_MAX_SECONDS = 8.0
POLL_INTERVAL_BACKOFF_FACTOR = 2.0
# A segment's poll may fail this many times in a row before its failure is
# reported; a timeout between failures resets the count.
CONSECUTIVE_POLL_ERROR_LIMIT = 2


def _next_backoff(current: float, *, maximum: float) -> float:
    return min(current * POLL_INTERVAL_BACKOFF_FACTOR, maximum)


@dataclass(frozen=True)
class SegmentRunnerSeams:
    """What the segment runner looks up and how it waits; defaults are deployed.

    ``modal_module`` looks up the segment worker class, ``groups`` replaces the
    region groups read from the installed model, and polls start
    ``poll_interval_seconds`` apart and back off to
    ``poll_interval_max_seconds``, waiting with ``sleep``.
    """

    modal_module: ModuleType = modal
    groups: Sequence[Sequence[str]] | None = None
    sleep: Callable[[float], None] = time.sleep
    poll_interval_seconds: float = POLL_INTERVAL_INITIAL_SECONDS
    poll_interval_max_seconds: float = POLL_INTERVAL_MAX_SECONDS


def _segment_worker_method(country: str) -> str:
    """Return the method that calculates one part of a ``country`` simulation."""
    method_name = SEGMENT_WORKER_METHOD_BY_COUNTRY.get(country)
    if method_name is None:
        msg = f"API v2 has no segment worker for {country!r} simulations"
        raise ValueError(msg)
    return method_name


class SegmentRunner:
    """Start, collect, and merge the parts of one logical simulation."""

    def __init__(  # noqa: PLR0913  # the simulation, then keyword-only app, runtime, cancellation, run and seams
        self,
        simulation: PlannedSimulationExecutionInput,
        *,
        app_name: str,
        runtime: ObservabilityRuntime,
        cancellation_requested: Callable[[], bool] | None = None,
        simulation_run_id: UUID | None = None,
        seams: SegmentRunnerSeams | None = None,
    ) -> None:
        """Take the simulation's country's segment worker method from ``app_name``.

        The method is the country's entry in
        ``SEGMENT_WORKER_METHOD_BY_COUNTRY``, a method of its Modal class,
        whose containers restore from a memory snapshot with the country's
        models loaded (``deployed_worker``). Modal looks the class up when
        ``run`` spawns the first segment, so an app without it fails there.
        A country with no entry raises ``ValueError`` here.

        ``cancellation_requested`` is checked between polls. Each segment's
        call is passed ``simulation_run_id``, the detailed-save simulation run
        this simulation records, if it records one, for its telemetry.
        """
        seams = seams or SegmentRunnerSeams()
        self.simulation = simulation
        self.simulation_run_id = simulation_run_id
        self.runtime = runtime
        self.sleep = seams.sleep
        self.poll_interval_initial_seconds = seams.poll_interval_seconds
        self.poll_interval_max_seconds = seams.poll_interval_max_seconds
        self.cancellation_requested = cancellation_requested or (lambda: False)
        self.groups = (
            [list(group) for group in seams.groups]
            if seams.groups is not None
            else None
        )
        self.child_function = deployed_worker(
            seams.modal_module,
            app_name,
            _segment_worker_method(simulation.geography.country),
        )

    def _groups(self) -> list[list[str]]:
        if self.groups is not None:
            return self.groups
        country = self.simulation.geography.country
        return segment_region_groups_for_model(
            country,
            _country_module(country).model,
            segment_dataset_kind(self.simulation),
        )

    def run(self) -> SimulationCalculation:
        """Start every segment, wait for all of them, and merge their results.

        A segment whose result cannot be read twice in a row raises
        ``RunExecutionError``, and a requested cancellation raises
        ``RunCancelledError``. Either way, every started segment is
        cancelled first. So it is when Modal pre-empts or cancels this worker,
        which it signals with a ``BaseException`` that is not an ``Exception``
        and which is then re-raised: Modal does not cancel spawned calls.
        """
        groups = self._groups()
        segments = build_segment_inputs(self.simulation, groups=groups)
        self.runtime.set_context(
            national_execution="segmented",
            segmented_group_count=len(segments),
        )
        handles: list[tuple[int, Any]] = []
        try:
            for segment in segments:
                with self.runtime.span(
                    V2_SIMULATION_STAGES.name(Stage.V2_SEGMENT_DISPATCH),
                    attributes={"segment_index": segment.segment_index},
                ):
                    call = self.child_function.spawn(
                        segment.model_dump(mode="python"),
                        observability_context=self.runtime.capture_context(),
                        **self._segment_record_keywords(),
                    )
                    # Kept inside the span, so an interruption as it closes
                    # still finds the call to cancel.
                    handles.append((segment.segment_index, call))
        except BaseException:
            self._cancel_all(handles)
            raise

        try:
            with self.runtime.span(V2_SIMULATION_STAGES.name(Stage.V2_SEGMENT_WAIT)):
                payloads = self._collect(handles)
        except BaseException as interruption:
            # Collection cancels the segments itself where a failure needs it.
            if not isinstance(interruption, Exception):
                self._cancel_all(handles)
            raise
        with self.runtime.span(V2_SIMULATION_STAGES.name(Stage.V2_SEGMENT_MERGE)):
            return merge_segment_results(
                self.simulation,
                payloads,
                groups=groups,
            )

    def _collect(self, handles: list[tuple[int, Any]]) -> list[object]:
        results: list[object | None] = [None] * len(handles)
        pending = set(range(len(handles)))
        poll_errors: dict[int, int] = {}
        current_sleep = self.poll_interval_initial_seconds
        poll_count = 0

        while pending:
            self._raise_if_cancelled(handles)
            progress_made = False
            for index in sorted(pending):
                segment_index, call = handles[index]
                poll_count += 1
                try:
                    results[index] = call.get(timeout=0)
                except TimeoutError:
                    poll_errors.pop(index, None)
                    continue
                except Exception as error:  # noqa: BLE001  # a segment's remote failure can be any exception type; it is retried once, then reported
                    attempts = poll_errors.get(index, 0) + 1
                    poll_errors[index] = attempts
                    if attempts < CONSECUTIVE_POLL_ERROR_LIMIT:
                        logger.warning(
                            "API v2 segment %d poll failed once; retrying (%s)",
                            segment_index,
                            type(error).__name__,
                        )
                        continue
                    detail = report_failure(
                        error,
                        FailureSite(
                            scope="segment_call",
                            default_code="segment_execution_failed",
                            attributes={
                                "simulation_role": self.simulation.role.value,
                                "evaluation_id": str(self.simulation.evaluation_id),
                                "simulation_execution_id": str(
                                    self.simulation.simulation_execution_id
                                ),
                                "segment_index": segment_index,
                            },
                            segment_index=segment_index,
                        ),
                        runtime=self.runtime,
                    )
                    self._cancel_all(handles)
                    raise RunExecutionError(detail) from None
                pending.discard(index)
                poll_errors.pop(index, None)
                progress_made = True
            self.runtime.set_context(segment_poll_count=poll_count)
            if pending and not progress_made:
                self._wait_with_cancellation(current_sleep, handles)
                current_sleep = _next_backoff(
                    current_sleep,
                    maximum=self.poll_interval_max_seconds,
                )
            elif progress_made:
                current_sleep = self.poll_interval_initial_seconds

        if any(result is None for result in results):
            msg = "API v2 segment collection is incomplete"
            raise RuntimeError(msg)
        return [result for result in results if result is not None]

    def _segment_record_keywords(self) -> dict[str, str]:
        """Return the keyword naming the simulation run, when there is one.

        A calculation that names no simulation run, such as a cliff
        calculation, records none.
        """
        if self.simulation_run_id is None:
            return {}
        return {"simulation_run_id": str(self.simulation_run_id)}

    def _wait_with_cancellation(
        self,
        seconds: float,
        handles: list[tuple[int, Any]],
    ) -> None:
        remaining = seconds
        while remaining > 0:
            self._raise_if_cancelled(handles)
            delay = min(1.0, remaining)
            self.sleep(delay)
            remaining -= delay
        self._raise_if_cancelled(handles)

    def _raise_if_cancelled(self, handles: list[tuple[int, Any]]) -> None:
        if not self.cancellation_requested():
            return
        self._cancel_all(handles)
        msg = "API v2 simulation was cancelled"
        raise RunCancelledError(msg)

    @staticmethod
    def _cancel_all(handles: list[tuple[int, Any]]) -> None:
        for handle in handles:
            _cancel_segment_call(handle)


def _cancel_segment_call(handle: tuple[int, Any]) -> None:
    _, call = handle
    try:
        call.cancel()
    except Exception as error:  # noqa: BLE001  # cancellation is best effort and must reach every call
        logger.warning("API v2 segment cancellation failed (%s)", type(error).__name__)


def run_segmented_simulation(
    simulation: PlannedSimulationExecutionInput,
    *,
    app_name: str,
    runtime: ObservabilityRuntime,
    cancellation_requested: Callable[[], bool] | None = None,
    simulation_run_id: UUID | None = None,
) -> SimulationCalculation:
    """Calculate ``simulation`` as region-group segments in ``app_name``; merge them.

    Each segment's telemetry names ``simulation_run_id``, when given.
    """
    return SegmentRunner(
        simulation,
        app_name=app_name,
        runtime=runtime,
        cancellation_requested=cancellation_requested,
        simulation_run_id=simulation_run_id,
    ).run()
