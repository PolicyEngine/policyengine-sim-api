"""Tests for the shared wait window of a Stage 12 report's child simulations."""

from __future__ import annotations

import importlib
import sys

import pytest
from fixtures.fake_modal import install_fake_modal
from policyengine_simulation_contract.stage12_simulation_workers import (
    worker_class_name,
)
from policyengine_simulation_executor.stage12_runtime import (
    coordination as coordination_module,
)
from policyengine_simulation_executor.stage12_timeouts import (
    REPORT_FINISHING_OWN_WORK_SECONDS,
)
from policyengine_stage12_persistence import RunStatus
from stage12_child_call_support import ScriptedChildInvoker
from stage12_fake_report_runs import (
    REPORT_RUN_ID,
    FakeReportRuns,
    economy_aggregate,
    report_run_context,
    report_run_input,
)
from stage12_fake_stores import FakeArtifacts
from stage12_runtime_support import coordinate_report, shared_output_plan

COORDINATOR_CALL_ID = "fc-coordinator"


class SteppedClock:
    def __init__(self, start_seconds=10_000.0):
        self.current_seconds = start_seconds

    def monotonic(self):
        return self.current_seconds

    def advance(self, elapsed_seconds):
        self.current_seconds += elapsed_seconds


def _declared_modal_timeouts(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    modal_app = importlib.import_module("src.modal.v2_app")
    # The coordinator spawns the simulation workers' class methods.
    return {
        name: options.get("timeout")
        for name, options in [*modal_app.app.function_calls, *modal_app.app.cls_calls]
    }


def _coordinate(report_runs, invoker, *, clock, output_plan_resolver, sleep):
    context = report_run_context()
    return coordinate_report(
        report_run_input().model_dump(mode="json"),
        context.model_dump(mode="json"),
        application_name=context.modal_application,
        coordinator_invocation_id=COORDINATOR_CALL_ID,
        artifacts=FakeArtifacts(),
        invoker=invoker,
        aggregator=economy_aggregate,
        report_runs=report_runs,
        output_plan_resolver=output_plan_resolver,
        monotonic=clock.monotonic,
        sleep=sleep,
    )


# After the child window closes, the coordinator still has to read both
# simulation outputs, aggregate them and record the outcome before Modal
# stops it.
MINIMUM_FINISHING_SECONDS = REPORT_FINISHING_OWN_WORK_SECONDS


def test_declared_modal_timeouts_fit_the_shared_wait_window(monkeypatch) -> None:
    declared_timeouts = _declared_modal_timeouts(monkeypatch)
    window_seconds = coordination_module.SIMULATION_WAIT_TIMEOUT_SECONDS
    worker_methods = (
        "run_single_simulation_us",
        "run_single_simulation_uk",
        "run_single_simulation_segment_us",
    )
    worker_classes = {worker_class_name(method) for method in worker_methods}
    child_worker_timeouts = {
        name: timeout
        for name, timeout in declared_timeouts.items()
        if name.startswith("run_single_simulation") or name in worker_classes
    }

    # No plain function of a worker method's name is deployed.
    assert set(child_worker_timeouts) == worker_classes
    # The window covers every worker's own Modal timeout.
    assert all(window_seconds >= timeout for timeout in child_worker_timeouts.values())
    assert (
        declared_timeouts["coordinate_report"]
        >= window_seconds + MINIMUM_FINISHING_SECONDS
    )


@pytest.mark.parametrize("setup_seconds", [0.0, 400.0, 2_000.0])
def test_child_wait_window_opens_when_the_coordinator_starts(
    monkeypatch,
    setup_seconds,
) -> None:
    declared_timeouts = _declared_modal_timeouts(monkeypatch)
    window_seconds = coordination_module.SIMULATION_WAIT_TIMEOUT_SECONDS
    clock = SteppedClock()
    coordinator_started_at = clock.monotonic()

    def slow_output_planning(_report):
        # Loading the country model is coordinator setup, not child time.
        clock.advance(setup_seconds)
        return shared_output_plan()

    report_runs = FakeReportRuns()
    invoker = ScriptedChildInvoker(clock=clock)

    with pytest.raises(RuntimeError, match="Stage 12 report coordination failed"):
        _coordinate(
            report_runs,
            invoker,
            clock=clock,
            output_plan_resolver=slow_output_planning,
            sleep=clock.advance,
        )

    probed_at = invoker.calls["baseline"].probed_at
    child_waits_began_after = probed_at[0] - coordinator_started_at
    window_closed_after = probed_at[-1] - coordinator_started_at
    assert child_waits_began_after == setup_seconds
    # Setup shortens the children's window rather than the time after it.
    assert window_closed_after == pytest.approx(window_seconds)
    assert probed_at[-1] - probed_at[0] == pytest.approx(window_seconds - setup_seconds)
    assert (
        declared_timeouts["coordinate_report"] - window_closed_after
        >= MINIMUM_FINISHING_SECONDS
    )
    run = report_runs.report_runs[REPORT_RUN_ID]
    assert run.status is RunStatus.FAILED
    assert run.error_message.startswith("simulation_wait_timeout: ")
    # Each worker is left to finish its run, which other reports reuse.
    assert [call.cancel_count for call in invoker.calls.values()] == [0, 0]


def test_exhausted_wait_window_gives_the_children_no_extra_time() -> None:
    window_seconds = coordination_module.SIMULATION_WAIT_TIMEOUT_SECONDS
    clock = SteppedClock()

    def setup_that_uses_the_whole_window(_report):
        clock.advance(window_seconds + 60.0)
        return shared_output_plan()

    report_runs = FakeReportRuns()
    invoker = ScriptedChildInvoker(clock=clock)

    with pytest.raises(RuntimeError, match="Stage 12 report coordination failed"):
        _coordinate(
            report_runs,
            invoker,
            clock=clock,
            output_plan_resolver=setup_that_uses_the_whole_window,
            sleep=lambda _: pytest.fail("an exhausted window must not wait"),
        )

    assert [len(call.probed_at) for call in invoker.calls.values()] == [1, 1]
    assert [call.cancel_count for call in invoker.calls.values()] == [0, 0]
    run = report_runs.report_runs[REPORT_RUN_ID]
    assert run.error_message.startswith("simulation_wait_timeout: ")
