"""Tests for how a Stage 12 worker calculates the simulation run its call names."""

from __future__ import annotations

import logging

import pytest
from policyengine_simulation_contract.stage12_execution import SimulationRole
from policyengine_simulation_executor.stage12_runtime import (
    SimulationCalculation,
    SimulationWorkerDependencies,
    run_single_simulation,
)
from policyengine_stage12_persistence import RunStatus
from stage12_fake_report_runs import (
    BASELINE_RUN_ID,
    FakeReportRuns,
    report_run_planned_simulation,
    simulation_run_context,
)
from stage12_fake_stores import FakeArtifacts, simulation_frames
from stage12_runtime_support import spm_calculation_provenance

WORKER_CALL_ID = "fc-baseline-worker"


def _run_worker(report_runs, *, simulation=None, **dependencies):
    simulation = simulation or report_run_planned_simulation(SimulationRole.BASELINE)
    dependencies.setdefault("artifacts", FakeArtifacts())
    return run_single_simulation(
        simulation.model_dump(mode="json"),
        simulation_run_context().model_dump(mode="json"),
        required_country="us",
        modal_call_id=WORKER_CALL_ID,
        dependencies=SimulationWorkerDependencies(
            report_runs=report_runs, **dependencies
        ),
    )


def test_single_worker_routes_eligible_us_calculation_to_segment_runner() -> None:
    simulation = report_run_planned_simulation(SimulationRole.BASELINE)
    received = []

    def segmented_calculator(value, cancellation_requested):
        received.append(value)
        assert cancellation_requested() is False
        return SimulationCalculation(frames=simulation_frames())

    _run_worker(
        FakeReportRuns(),
        simulation=simulation,
        calculator=lambda _: pytest.fail("monolithic calculator was selected"),
        segmented_calculator=segmented_calculator,
    )

    assert received == [simulation]


def test_single_worker_honors_explicit_segmentation_opt_out() -> None:
    simulation = report_run_planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"options": {"segmented": False}}
    )
    segmented_calls = []

    def unexpected_segmented(value, cancellation_requested):
        segmented_calls.append(value)
        return SimulationCalculation(frames=simulation_frames())

    _run_worker(
        FakeReportRuns(),
        simulation=simulation,
        calculator=lambda _: simulation_frames(),
        segmented_calculator=unexpected_segmented,
    )

    assert segmented_calls == []


def test_single_worker_treats_a_failed_run_read_as_not_stopped(caplog) -> None:
    class RunReadFailingReportRuns(FakeReportRuns):
        def __init__(self):
            super().__init__()
            self.fail_reads = False

        def get_simulation_run(self, simulation_run_id):
            if self.fail_reads:
                msg = "run read contains sensitive details"
                raise ConnectionError(msg)
            return super().get_simulation_run(simulation_run_id)

    report_runs = RunReadFailingReportRuns()
    checks = []

    def segmented_calculator(_value, cancellation_requested):
        report_runs.fail_reads = True
        checks.append(cancellation_requested())
        report_runs.fail_reads = False
        return SimulationCalculation(frames=simulation_frames())

    with caplog.at_level(
        logging.WARNING,
        logger="policyengine_simulation_executor.stage12_runtime.simulation_runs",
    ):
        _run_worker(report_runs, segmented_calculator=segmented_calculator)

    assert checks == [False]
    assert (
        f"Could not read simulation run {BASELINE_RUN_ID} (ConnectionError)"
        in caplog.text
    )
    assert "sensitive" not in caplog.text
    assert report_runs.simulation_runs[BASELINE_RUN_ID].status is RunStatus.SUCCEEDED


def test_single_worker_retains_detached_calculation_provenance() -> None:
    provenance = spm_calculation_provenance()

    result = _run_worker(
        FakeReportRuns(),
        calculator=lambda _: SimulationCalculation(
            frames=simulation_frames(),
            calculation_provenance=provenance,
        ),
    )

    assert result["calculation_provenance"] == provenance.model_dump(
        mode="json", by_alias=True
    )
    assert "spm_config" not in result["calculation_provenance"]
