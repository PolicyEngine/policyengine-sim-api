"""Tests for how a Stage 12 worker records and reports its simulation run's failure."""

from __future__ import annotations

import pytest
from policyengine_simulation_contract.spm import SPMInputError
from policyengine_simulation_contract.stage12_execution import SimulationRole
from policyengine_simulation_executor.stage12_runtime import (
    SimulationWorkerDependencies,
    run_single_simulation,
)
from policyengine_simulation_executor.stage12_runtime import (
    simulation as simulation_module,
)
from policyengine_stage12_persistence import RunStatus
from sqlalchemy.exc import OperationalError
from stage12_fake_report_runs import (
    BASELINE_RUN_ID,
    FakeReportRuns,
    report_run_planned_simulation,
    simulation_run_context,
)
from stage12_fake_stores import FakeArtifacts, simulation_frames
from stage12_runtime_support import (
    RecordingRuntime,
    TelemetryRecordingRuntime,
    connection_limit_error,
    summary_correlation_id,
    summary_failure_cause,
)

WORKER_CALL_ID = "fc-baseline-worker"


def _run_worker(report_runs, *, calculator, simulation=None, **dependencies):
    simulation = simulation or report_run_planned_simulation(SimulationRole.BASELINE)
    dependencies.setdefault("artifacts", FakeArtifacts())
    return run_single_simulation(
        simulation.model_dump(mode="json"),
        simulation_run_context().model_dump(mode="json"),
        required_country="us",
        modal_call_id=WORKER_CALL_ID,
        dependencies=SimulationWorkerDependencies(
            report_runs=report_runs, calculator=calculator, **dependencies
        ),
    )


def _recorded_failure(report_runs) -> tuple[str, str]:
    """Return the failed simulation run's recorded code and summary."""
    run = report_runs.simulation_runs[BASELINE_RUN_ID]
    assert run.status is RunStatus.FAILED
    error_code, _separator, error_summary = run.error_message.partition(": ")
    return error_code, error_summary


def test_single_worker_exposes_only_a_bounded_failure() -> None:
    report_runs = FakeReportRuns()

    def fail(_simulation):
        msg = "country package calculation failed"
        raise RuntimeError(msg)

    with pytest.raises(
        RuntimeError, match="Stage 12 simulation execution failed"
    ) as error:
        _run_worker(report_runs, calculator=fail)

    assert "country package calculation failed" not in str(error.value)
    error_code, error_summary = _recorded_failure(report_runs)
    assert error_code == "simulation_execution_failed"
    assert summary_failure_cause(error_summary) == (
        "RuntimeError in v2_economy_calculation (baseline): "
        "country package calculation failed"
    )


def test_single_worker_persists_and_records_a_redacted_cause() -> None:
    report_runs = FakeReportRuns()
    runtime = RecordingRuntime()

    def fail(_simulation):
        msg = "could not reach postgresql://runtime:database-secret@db.example/postgres"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(report_runs, calculator=fail, runtime=runtime)

    _error_code, error_summary = _recorded_failure(report_runs)
    assert summary_failure_cause(error_summary) == (
        "RuntimeError in v2_economy_calculation (baseline): "
        "could not reach postgresql://[REDACTED]@db.example/postgres"
    )
    assert "database-secret" not in error_summary
    [recorded_cause] = runtime.recorded_exceptions
    assert str(recorded_cause) == error_summary


def test_single_worker_names_the_failing_artifact_write_stage() -> None:
    class FailingSimulationArtifacts(FakeArtifacts):
        def write_simulation_run_output(self, *_args, **_kwargs):
            msg = "bucket write rejected"
            raise OSError(msg)

    report_runs = FakeReportRuns()

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(
            report_runs,
            calculator=lambda _: simulation_frames(),
            artifacts=FailingSimulationArtifacts(),
        )

    _error_code, error_summary = _recorded_failure(report_runs)
    assert summary_failure_cause(error_summary) == (
        "OSError in v2_economy_simulation_artifact_write (baseline): "
        "bucket write rejected"
    )


def test_single_worker_preserves_typed_failure_values() -> None:
    report_runs = FakeReportRuns()

    def fail(_simulation):
        msg = "SPM_YEAR_UNAVAILABLE"
        raise SPMInputError(msg, "No SPM values for 2026")

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(report_runs, calculator=fail)

    assert _recorded_failure(report_runs) == (
        "SPM_YEAR_UNAVAILABLE",
        "No SPM values for 2026",
    )


def test_single_worker_rejects_bare_year_policy_period_before_calculation() -> None:
    report_runs = FakeReportRuns()
    simulation = report_run_planned_simulation(SimulationRole.BASELINE).model_copy(
        update={
            "policy": {"gov.irs.credits.ctc.amount.base[0].amount": {"2026": 3_000}}
        }
    )

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(
            report_runs,
            simulation=simulation,
            calculator=lambda _: pytest.fail("calculation must not start"),
        )

    assert _recorded_failure(report_runs) == (
        "invalid_policy_period",
        "Policy parameter 'gov.irs.credits.ctc.amount.base[0].amount' has invalid "
        "effective period '2026'; expected YYYY-MM-DD or "
        "YYYY-MM-DD.YYYY-MM-DD.",
    )


def test_single_worker_builds_its_store_with_the_worker_runtime(monkeypatch) -> None:
    report_runs = FakeReportRuns()
    store_runtimes = []

    def record_store_runtime(runtime):
        store_runtimes.append(runtime)
        return report_runs

    monkeypatch.setattr(simulation_module, "report_run_store", record_store_runtime)
    runtime = RecordingRuntime()

    run_single_simulation(
        report_run_planned_simulation(SimulationRole.BASELINE).model_dump(mode="json"),
        simulation_run_context().model_dump(mode="json"),
        required_country="us",
        modal_call_id=WORKER_CALL_ID,
        dependencies=SimulationWorkerDependencies(
            artifacts=FakeArtifacts(),
            calculator=lambda _: simulation_frames(),
            runtime=runtime,
        ),
    )

    # The run store reports each connection retry through this runtime.
    assert store_runtimes == [runtime]
    assert report_runs.simulation_runs[BASELINE_RUN_ID].status is RunStatus.SUCCEEDED


def test_single_worker_reports_failure_before_an_unwritable_failure_record() -> None:
    ordered_events: list[tuple[str, object]] = []

    class UnwritableFailureRuns(FakeReportRuns):
        def fail_simulation_run(self, simulation_run_id, *, error_message, **values):
            ordered_events.append(("failure_write", error_message))
            raise connection_limit_error()

    report_runs = UnwritableFailureRuns()
    calculation_error = ValueError("country column missing from household data")

    def fail(_simulation):
        raise calculation_error

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(
            report_runs,
            calculator=fail,
            runtime=TelemetryRecordingRuntime(ordered_events),
        )

    original_report, failure_write, persistence_report = ordered_events
    assert original_report[0] == "telemetry"
    _message, attributes, reported_error = original_report[1]
    assert reported_error is calculation_error
    failure_summary = failure_write[1].removeprefix("simulation_execution_failed: ")
    assert attributes == {
        "failure_scope": "simulation_execution",
        "simulation_role": "baseline",
        "simulation_run_id": str(BASELINE_RUN_ID),
        "correlation_id": summary_correlation_id(failure_summary),
    }
    assert failure_write[0] == "failure_write"
    assert summary_failure_cause(failure_summary) == (
        "ValueError in v2_economy_calculation (baseline): "
        "country column missing from household data"
    )
    assert persistence_report[0] == "telemetry"
    assert persistence_report[1][0] == (
        "Stage 12 failure record could not be persisted"
    )
    assert isinstance(persistence_report[1][2], OperationalError)
    run = report_runs.simulation_runs[BASELINE_RUN_ID]
    assert (run.status, run.modal_call_id) == (RunStatus.RUNNING, WORKER_CALL_ID)


def test_single_worker_rejects_frames_that_do_not_satisfy_the_output_plan() -> None:
    report_runs = FakeReportRuns()
    frames = simulation_frames()
    frames["person"] = frames["person"].drop(columns=["age"])

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        _run_worker(report_runs, calculator=lambda _: frames)

    error_code, _error_summary = _recorded_failure(report_runs)
    assert error_code == "simulation_execution_failed"
