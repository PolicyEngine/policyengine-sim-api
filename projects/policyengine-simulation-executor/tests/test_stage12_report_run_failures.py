"""How a report run's coordinator and its workers report and record a failure.

Each failure is reported once, as a log record and as the failing
operation's redacted cause, and recorded on the run it fails. The
coordinator checks its call against the report before it starts a worker,
sees a worker's failure on its first probe, and refuses outputs that don't
line up.
"""

from __future__ import annotations

import logging
import re
from types import SimpleNamespace

import pytest
from policyengine_simulation_contract.stage12_execution import (
    RowIdentity,
    SimulationRole,
)
from policyengine_simulation_executor.stage12_runtime import (
    SegmentRunnerSeams,
    SimulationWorkerDependencies,
    Stage12SegmentRunner,
    run_single_simulation,
)
from policyengine_simulation_executor.stage12_runtime.partition import US_REGION_GROUPS
from policyengine_stage12_persistence import RunStatus
from stage12_child_call_support import (
    ChildCallScript,
    RefusingDispatchInvoker,
    ScriptedChildCall,
    ScriptedChildInvoker,
)
from stage12_fake_report_runs import (
    BASELINE_RUN_ID,
    REFORM_RUN_ID,
    REPORT_RUN_ID,
    FakeReportRuns,
    economy_aggregate,
    report_run_context,
    report_run_input,
    report_run_planned_simulation,
    simulation_run_context,
)
from stage12_fake_stores import FakeArtifacts
from stage12_run_worker_support import RunWorkerInvoker
from stage12_runtime_support import (
    RecordingRuntime,
    coordinate_report,
    summary_correlation_id,
)

COORDINATOR_CALL_ID = "fc-coordinator"
WORKER_CALL_ID = "fc-baseline-worker"


class ExceptionRecordingRuntime(RecordingRuntime):
    """Record every telemetry call that can report a failure."""

    def __init__(self) -> None:
        super().__init__()
        self.reports: list[tuple[str, object, dict, object]] = []

    def log(self, message, *, severity="INFO", attributes=None, error=None):
        self.reports.append(("log", message, dict(attributes or {}), error))

    def record_exception(self, error, *, handled, status_code=None):
        self.reports.append(("exception", None, {}, error))

    def event(self, name, *, attributes=None, **_options):
        self.reports.append(("event", name, dict(attributes or {}), None))

    def set_context(self, **_attributes):
        return None


def _coordinate(report_runs, invoker, artifacts, *, context=None, **seams):
    context = context or report_run_context()
    return coordinate_report(
        report_run_input().model_dump(mode="json"),
        context.model_dump(mode="json"),
        application_name=seams.pop("application_name", context.modal_application),
        coordinator_invocation_id=COORDINATOR_CALL_ID,
        artifacts=artifacts,
        invoker=invoker,
        aggregator=seams.pop("aggregator", economy_aggregate),
        report_runs=report_runs,
        **seams,
    )


def _recorded_summary(run) -> str:
    """Return the summary part of a failed run's recorded ``code: summary``."""
    assert run.status is RunStatus.FAILED
    _error_code, _separator, error_summary = run.error_message.partition(": ")
    return error_summary


@pytest.mark.parametrize(
    ("context_update", "application_name", "message"),
    [
        (
            {},
            "another-application",
            "report coordinator application differs from dispatch context",
        ),
        (
            {"worker_version": "9.9.9"},
            None,
            "report worker version differs from dispatch context",
        ),
        (
            {"bundle_manifest_sha256": "c" * 64},
            None,
            "report bundle digest differs from dispatch context",
        ),
    ],
)
def test_a_call_describing_another_worker_fails_the_report_run_before_any_worker(
    context_update, application_name, message
) -> None:
    report_runs, artifacts = FakeReportRuns(), FakeArtifacts()
    invoker = RunWorkerInvoker(report_runs, artifacts)
    context = report_run_context().model_copy(update=context_update)

    with pytest.raises(RuntimeError, match="coordination failed"):
        _coordinate(
            report_runs,
            invoker,
            artifacts,
            context=context,
            application_name=application_name or context.modal_application,
        )

    run = report_runs.report_runs[REPORT_RUN_ID]
    assert run.error_message == f"report_run_input_mismatch: {message}"
    assert invoker.call_ids == []
    assert all(not run.writes for run in report_runs.simulation_runs.values())


class MisalignedReformInvoker(RunWorkerInvoker):
    """Run the real workers, but return the reform's output with ``update``."""

    def __init__(self, report_runs, artifacts, *, update) -> None:
        super().__init__(report_runs, artifacts)
        self.update = update

    def worker_call(self, request, call_id):
        call = super().worker_call(request, call_id)
        if request.simulation["role"] != "reform":
            return call
        update = self.update

        class MisalignedCall:
            object_id = call.object_id

            def get(self, *, timeout=None):
                return {**call.get(timeout=timeout), **update}

            def cancel(self):
                call.cancel()

        return MisalignedCall()


@pytest.mark.parametrize(
    ("update", "message"),
    [
        (
            {
                "row_identity": RowIdentity(
                    identifier_columns=("household.household_id",),
                    row_count=1,
                    identity_sha256="f" * 64,
                ).model_dump(mode="json")
            },
            "simulation artifacts have incompatible stable row identities",
        ),
        (
            {"output_plan_sha256": "f" * 64},
            "simulation artifacts do not satisfy the report output plan",
        ),
    ],
    ids=["row-identity", "output-plan"],
)
def test_a_worker_output_that_does_not_line_up_fails_the_report_run(
    update, message
) -> None:
    report_runs, artifacts = FakeReportRuns(), FakeArtifacts()
    invoker = MisalignedReformInvoker(report_runs, artifacts, update=update)
    aggregated = []

    try:
        with pytest.raises(RuntimeError, match="coordination failed"):
            _coordinate(
                report_runs,
                invoker,
                artifacts,
                aggregator=lambda **values: aggregated.append(values),
            )
    finally:
        invoker.executor.shutdown(wait=True)

    assert aggregated == []
    run = report_runs.report_runs[REPORT_RUN_ID]
    assert run.status is RunStatus.FAILED
    assert message in run.error_message
    # Both workers recorded their own runs, which stay reusable.
    assert all(
        simulation_run.status is RunStatus.SUCCEEDED
        for simulation_run in report_runs.simulation_runs.values()
    )


@pytest.mark.parametrize(
    ("failed_role", "pending_role"),
    [("reform", "baseline"), ("baseline", "reform")],
)
def test_a_worker_failure_is_seen_on_its_first_probe(failed_role, pending_role) -> None:
    report_runs = FakeReportRuns()
    failed_run_id = REFORM_RUN_ID if failed_role == "reform" else BASELINE_RUN_ID

    def worker_records_its_failure():
        failed_run = report_runs.simulation_runs[failed_run_id]
        failed_run.status = RunStatus.FAILED
        failed_run.error_message = "invalid_policy_period: The period is invalid."

    invoker = ScriptedChildInvoker(
        wait_errors={failed_role: RuntimeError("remote wrapper")},
        during_wait={failed_role: worker_records_its_failure},
    )

    with pytest.raises(RuntimeError, match="coordination failed"):
        _coordinate(
            report_runs,
            invoker,
            FakeArtifacts(),
            sleep=lambda _: pytest.fail("the failure is seen before any sleep"),
        )

    assert len(invoker.calls[failed_role].probed_at) == 1
    # Probes go in role order, so only a pending baseline is probed first.
    assert len(invoker.calls[pending_role].probed_at) == (
        1 if pending_role == "baseline" else 0
    )
    # The other worker is left to finish its run, which other reports reuse.
    assert invoker.calls[pending_role].cancel_count == 0
    run = report_runs.report_runs[REPORT_RUN_ID]
    assert run.error_message == "invalid_policy_period: The period is invalid."


def _fail_simulation_calculation(runtime):
    report_runs = FakeReportRuns()
    calculation_error = ValueError("calculation contains sensitive details")

    def fail(_simulation):
        raise calculation_error

    with pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"):
        run_single_simulation(
            report_run_planned_simulation(SimulationRole.BASELINE).model_dump(
                mode="json"
            ),
            simulation_run_context().model_dump(mode="json"),
            required_country="us",
            modal_call_id=WORKER_CALL_ID,
            dependencies=SimulationWorkerDependencies(
                report_runs=report_runs,
                artifacts=FakeArtifacts(),
                calculator=fail,
                runtime=runtime,
            ),
        )
    return calculation_error, _recorded_summary(
        report_runs.simulation_runs[BASELINE_RUN_ID]
    )


def _fail_worker_call(runtime):
    report_runs = FakeReportRuns()
    worker_error = LookupError("baseline failure contains sensitive details")
    invoker = ScriptedChildInvoker(wait_errors={"baseline": worker_error})

    with pytest.raises(RuntimeError, match="coordination failed"):
        _coordinate(report_runs, invoker, FakeArtifacts(), runtime=runtime)
    return worker_error, _recorded_summary(report_runs.report_runs[REPORT_RUN_ID])


def _fail_worker_start(runtime):
    report_runs = FakeReportRuns()
    start_error = ConnectionError("dispatch contains sensitive details")

    with pytest.raises(RuntimeError, match="coordination failed"):
        _coordinate(
            report_runs,
            RefusingDispatchInvoker(start_error),
            FakeArtifacts(),
            runtime=runtime,
        )
    return start_error, _recorded_summary(report_runs.report_runs[REPORT_RUN_ID])


def _fail_report_aggregation(runtime):
    report_runs, artifacts = FakeReportRuns(), FakeArtifacts()
    invoker = RunWorkerInvoker(report_runs, artifacts)
    aggregation_error = ValueError("aggregation contains sensitive details")

    def fail_aggregation(**_values):
        raise aggregation_error

    try:
        with pytest.raises(RuntimeError, match="coordination failed"):
            _coordinate(
                report_runs,
                invoker,
                artifacts,
                aggregator=fail_aggregation,
                runtime=runtime,
            )
    finally:
        invoker.executor.shutdown(wait=True)
    return aggregation_error, _recorded_summary(report_runs.report_runs[REPORT_RUN_ID])


@pytest.mark.parametrize(
    "fail",
    [
        _fail_simulation_calculation,
        _fail_worker_call,
        _fail_worker_start,
        _fail_report_aggregation,
    ],
)
@pytest.mark.parametrize("with_runtime", [True, False], ids=["runtime", "no-runtime"])
def test_an_unexpected_failure_is_reported_exactly_once(
    caplog,
    fail,
    with_runtime,
) -> None:
    runtime = ExceptionRecordingRuntime() if with_runtime else None

    with caplog.at_level(logging.DEBUG):
        original_error, error_summary = fail(runtime)

    correlation_id = summary_correlation_id(error_summary)
    logged_failures = [record for record in caplog.records if record.exc_info]
    if runtime is not None:
        [(kind, message, attributes, reported_error)] = [
            report for report in runtime.reports if report[0] == "log"
        ]
        assert (kind, message) == ("log", "Stage 12 execution failed")
        assert reported_error is original_error
        assert attributes["correlation_id"] == correlation_id
        # The redacted cause, never the original error, is also attached to
        # the failing operation, once.
        [recorded_cause] = [
            report[3] for report in runtime.reports if report[0] == "exception"
        ]
        assert str(recorded_cause) == error_summary
        assert sorted(report[0] for report in runtime.reports) == ["exception", "log"]
        assert logged_failures == []
    else:
        [logged_failure] = logged_failures
        assert logged_failure.exc_info[1] is original_error
        assert f"correlation_id={correlation_id}" in logged_failure.getMessage()


def test_a_segment_failure_is_reported_exactly_once(caplog) -> None:
    report_runs = FakeReportRuns()
    simulation = report_run_planned_simulation(SimulationRole.BASELINE)
    runtime = ExceptionRecordingRuntime()
    segment_error = RuntimeError("segment contains sensitive details")

    class SegmentFunction:
        def spawn(self, payload, *, observability_context, simulation_run_id):
            segment_index = payload["segment_index"]
            # The first segment fails on every probe; the others keep running.
            return ScriptedChildCall(
                f"segment-{segment_index}",
                script=ChildCallScript(
                    wait_error=segment_error if segment_index == 0 else None
                ),
            )

    class SegmentWorkerClass:
        def hydrate(self):
            return self

        def __call__(self):
            return SimpleNamespace(run_single_simulation_segment_us=SegmentFunction())

    class SegmentWorkerLookup:
        @staticmethod
        def from_name(_app_name, _class_name):
            return SegmentWorkerClass()

    def segmented_calculator(value, cancellation_requested):
        return Stage12SegmentRunner(
            value,
            app_name="stage12-app",
            runtime=runtime,
            cancellation_requested=cancellation_requested,
            simulation_run_id=BASELINE_RUN_ID,
            seams=SegmentRunnerSeams(
                modal_module=SimpleNamespace(Cls=SegmentWorkerLookup),
                groups=US_REGION_GROUPS,
                sleep=lambda _seconds: None,
            ),
        ).run()

    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(RuntimeError, match="Stage 12 simulation execution failed"),
    ):
        run_single_simulation(
            simulation.model_dump(mode="json"),
            simulation_run_context().model_dump(mode="json"),
            required_country="us",
            modal_call_id=WORKER_CALL_ID,
            dependencies=SimulationWorkerDependencies(
                report_runs=report_runs,
                artifacts=FakeArtifacts(),
                calculator=lambda _: pytest.fail("monolithic calculator was selected"),
                segmented_calculator=segmented_calculator,
                runtime=runtime,
            ),
        )

    baseline = report_runs.simulation_runs[BASELINE_RUN_ID]
    assert baseline.error_message.startswith("segment_execution_failed: ")
    error_summary = _recorded_summary(baseline)
    [(kind, message, attributes, reported_error)] = [
        report for report in runtime.reports if report[0] == "log"
    ]
    [recorded_cause] = [
        report[3] for report in runtime.reports if report[0] == "exception"
    ]
    assert str(recorded_cause) == error_summary
    assert (kind, message) == ("log", "Stage 12 execution failed")
    assert reported_error is segment_error
    assert attributes["stage12_failure_scope"] == "segment_call"
    assert attributes["simulation_role"] == "baseline"
    assert attributes["segment_index"] == 0
    assert attributes["correlation_id"] == summary_correlation_id(
        re.sub(r"^Segment 0: ", "", error_summary)
    )
    assert [record for record in caplog.records if record.exc_info] == []
