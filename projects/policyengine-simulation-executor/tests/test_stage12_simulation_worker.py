"""Characterization tests for the Stage 12 single-simulation worker's phases."""

from __future__ import annotations

from contextlib import nullcontext

from policyengine_simulation_contract.stage12_execution import SimulationRole
from policyengine_simulation_executor.stage12_runtime import (
    SimulationWorkerDependencies,
    run_single_simulation,
)
from policyengine_simulation_executor.stage12_runtime import (
    simulation as simulation_module,
)
from policyengine_simulation_executor.stage12_runtime.failure_causes import (
    StageProgress,
)
from stage12_fake_report_runs import (
    FakeReportRuns,
    report_run_planned_simulation,
    simulation_run_context,
)
from stage12_fake_stores import FakeArtifacts, simulation_frames

WORKER_CALL_ID = "fc-baseline-worker"


class SpanRecordingRuntime:
    def __init__(self) -> None:
        self.spans: list[str] = []

    def span(self, name, *_args, **_kwargs):
        self.spans.append(name)
        return nullcontext()


def _run(*, calculator, runtime):
    simulation = report_run_planned_simulation(SimulationRole.BASELINE)
    return run_single_simulation(
        simulation.model_dump(mode="json"),
        simulation_run_context().model_dump(mode="json"),
        required_country="us",
        modal_call_id=WORKER_CALL_ID,
        dependencies=SimulationWorkerDependencies(
            report_runs=FakeReportRuns(),
            artifacts=FakeArtifacts(),
            calculator=calculator,
            runtime=runtime,
        ),
    )


def test_default_calculator_receives_the_runtime_and_times_itself(monkeypatch):
    runtime = SpanRecordingRuntime()
    calls = []

    def calculate(planned, *, runtime=None, progress=None):
        calls.append((planned.role, runtime, progress))
        return simulation_frames()

    monkeypatch.setattr(simulation_module, "calculate_simulation_frames", calculate)

    _run(calculator=calculate, runtime=runtime)

    [(role, received_runtime, received_progress)] = calls
    assert role is SimulationRole.BASELINE
    assert received_runtime is runtime
    # The worker's own stage tracker, so a failure names the calculation stage.
    assert isinstance(received_progress, StageProgress)
    assert received_progress.process_role == "baseline"
    assert runtime.spans == [
        "v2_economy_input_write",
        "v2_economy_simulation_artifact_write",
    ]


def test_injected_calculator_is_timed_by_the_worker():
    runtime = SpanRecordingRuntime()
    calls = []

    def calculate(planned):
        calls.append(planned.role)
        return simulation_frames()

    _run(calculator=calculate, runtime=runtime)

    assert calls == [SimulationRole.BASELINE]
    assert runtime.spans == [
        "v2_economy_input_write",
        "v2_economy_calculation",
        "v2_economy_simulation_artifact_write",
    ]
