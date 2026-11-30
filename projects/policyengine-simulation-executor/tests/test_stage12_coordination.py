"""Characterization tests for Stage 12 report coordination state and order."""

from __future__ import annotations

import re
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from policyengine_simulation_contract.stage12_execution import (
    ComparisonRunAggregationStatus,
    ComparisonRunLifecycleStatus,
    ResultComparisonStatus,
)
from policyengine_simulation_executor.stage12_runtime import (
    CoordinatorDependencies,
    CoordinatorInvocation,
    coordinated_simulations,
    coordination,
    coordination_core,
    parent_claim,
    report_coordination,
)
from stage12_child_call_support import ConcurrentInvoker
from stage12_fake_stores import FakeArtifacts, FakeStore
from stage12_runtime_support import (
    BASELINE_ID,
    EVALUATION_ID,
    NOW,
    REFORM_ID,
    aggregate_payload,
    child_record,
    coordinate_report,
    invocation_context,
    parent_record,
    report_execution_input,
    shared_output_plan,
)

CLAIMED_AT = datetime(2026, 9, 15, 1, 0, tzinfo=UTC)
PLACEHOLDER_ID = UUID("00000000-0000-4000-8000-0000000000ff")
# The redacted causes the report and its children record for these failures.
DISPATCH_FAILURE_SUMMARY = (
    "ConnectionError in stage12_child_dispatch (baseline): "
    "dispatch rejected with sensitive detail"
)
RETAINED_DIGEST_FAILURE_SUMMARY = (
    "ValueError after stage12_child_state_create: "
    "retained child artifact digest mismatch"
)
# report_failure ends every recorded summary with the failure's correlation ID.
CORRELATION_SUFFIX = r" \(correlation_id=[0-9a-f]{32}\)"


def _assert_failure_summary(recorded: str | None, expected: str) -> None:
    assert recorded is not None
    assert re.fullmatch(re.escape(expected) + CORRELATION_SUFFIX, recorded), recorded


class FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        assert tz is UTC
        return CLAIMED_AT


@pytest.fixture
def fixed_clock(monkeypatch):
    # Every module that reads the clock while it coordinates a report.
    monkeypatch.setattr(coordinated_simulations, "datetime", FixedClock)
    monkeypatch.setattr(parent_claim, "datetime", FixedClock)
    monkeypatch.setattr(report_coordination, "datetime", FixedClock)
    monkeypatch.setattr(report_coordination, "uuid4", lambda: PLACEHOLDER_ID)


class TracingRuntime:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, object]]] = []

    @contextmanager
    def operation(self, name, *, attributes=None, **_kwargs):
        self.events.append(("operation", name, dict(attributes or {})))
        yield

    def span(self, name, *, attributes=None):
        self.events.append(("span", name, dict(attributes or {})))
        return nullcontext()

    def capture_context(self):
        self.events.append(("capture_context", "", {}))
        return {"traceparent": "trace"}


class FailingSpawnInvoker:
    def __init__(self, store=None, succeeded_child=None):
        self.store = store
        self.succeeded_child = succeeded_child
        self.spawns = []

    def spawn(self, request):
        self.spawns.append(request)
        if self.succeeded_child is not None:
            self.store.children[self.succeeded_child.simulation_execution_id] = (
                self.succeeded_child
            )
        msg = "dispatch rejected with sensitive detail"
        raise ConnectionError(msg)

    def restore(self, invocation_id):
        msg = f"unexpected restore {invocation_id}"
        raise AssertionError(msg)


def _coordinate(context=None, parent=None, **dependencies):
    context = context or invocation_context()
    dependencies.setdefault("application_name", context.modal_application)
    dependencies.setdefault("coordinator_invocation_id", "coordinator-1")
    dependencies.setdefault("aggregator", lambda **_: aggregate_payload())
    dependencies.setdefault("artifacts", FakeArtifacts())
    dependencies.setdefault("invoker", ConcurrentInvoker(dependencies["artifacts"]))
    return coordinate_report(
        report_execution_input().model_dump(mode="json"),
        context.model_dump(mode="json"),
        (parent or parent_record()).model_dump(mode="json"),
        **dependencies,
    )


def _succeeded_child(simulation, artifacts):
    descriptor = artifacts.add_simulation(simulation)
    return child_record(simulation).model_copy(
        update={
            "status": ComparisonRunLifecycleStatus.SUCCEEDED,
            "output_uri": descriptor.artifact.uri,
            "output_sha256": descriptor.artifact.content_sha256,
            "output_schema_version": 1,
            "row_identity_columns": descriptor.row_identity.identifier_columns,
            "row_count": descriptor.row_identity.row_count,
            "row_identity_sha256": descriptor.row_identity.identity_sha256,
            "completed_at": NOW,
        }
    )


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
def test_dispatch_context_must_match_the_report(
    context_update, application_name, message
):
    store = FakeStore()
    context = invocation_context().model_copy(update=context_update)

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _coordinate(
            context,
            store=store,
            application_name=application_name or context.modal_application,
        )

    assert store.parent is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("evaluation_id", UUID("00000000-0000-0000-0000-0000000000aa")),
        ("environment", "production"),
        ("originating_request_id", "request-2"),
        ("worker_version", "5.3.0"),
        ("modal_application", "another-application"),
        ("version_manifest_sha256", "c" * 64),
        ("policyengine_version", "5.3.0"),
        ("country_package_name", "policyengine-uk"),
        ("country_package_version", "9.9.9"),
        ("country", "uk"),
        ("dataset_identity", "another-dataset"),
        ("dataset_uri", "hf://policyengine/data/another.h5@revision"),
        ("data_package_name", "another-data"),
        ("data_package_version", "9.9.9"),
        ("data_artifact_revision", "another-revision"),
        ("created_at", NOW + timedelta(seconds=1)),
        ("retention_expires_at", NOW + timedelta(days=29)),
        ("status", ComparisonRunLifecycleStatus.RUNNING),
        ("aggregation_status", ComparisonRunAggregationStatus.RUNNING),
        ("coordinator_invocation_id", "coordinator-0"),
        ("production_identity", "direct:another"),
        ("incumbent_execution_id", "production-job-1"),
        ("comparison_status", ResultComparisonStatus.PENDING),
    ],
)
def test_submitted_direct_parent_must_describe_the_invocation(field, value):
    store = FakeStore()
    messages = {
        "status": "submitted parent must be pending",
        "aggregation_status": "submitted parent aggregation must not be started",
        "coordinator_invocation_id": (
            "submitted parent must not contain an invocation identifier"
        ),
        "production_identity": "direct parent identity does not match its report",
        "incumbent_execution_id": (
            "direct parent must not name a production execution"
        ),
        "comparison_status": "direct parent must not request result comparison",
    }

    message = messages.get(field, f"submitted parent {field} does not match invocation")

    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        _coordinate(
            parent=parent_record().model_copy(update={field: value}), store=store
        )

    assert store.parent is None


@pytest.mark.parametrize(
    "update",
    [
        {"production_identity": "production-job-2"},
        {"incumbent_execution_id": "production-job-2"},
        {"incumbent_execution_id": None},
    ],
)
def test_submitted_automatic_parent_must_name_the_production_job(update):
    store = FakeStore()
    context = invocation_context().model_copy(
        update={"production_function_call_id": "production-job-1"}
    )
    parent = parent_record().model_copy(
        update={
            "production_identity": "production-job-1",
            "incumbent_execution_id": "production-job-1",
            "comparison_status": ResultComparisonStatus.PENDING,
            **update,
        }
    )

    with pytest.raises(
        ValueError,
        match=r"^automatic parent does not match the production execution$",
    ):
        _coordinate(context, parent, store=store)

    assert store.parent is None


def test_existing_parent_with_another_identifier_is_rejected_unwrapped():
    store = FakeStore()
    store.parent = parent_record().model_copy(
        update={"evaluation_id": UUID("00000000-0000-0000-0000-0000000000aa")}
    )

    with pytest.raises(
        ValueError,
        match=r"^existing comparison identity has a different report identifier$",
    ):
        _coordinate(store=store)


@pytest.mark.usefixtures("fixed_clock")
@pytest.mark.parametrize("previous_start", [None, NOW + timedelta(minutes=5)])
def test_failed_parent_is_reclaimed_keeping_its_first_start(previous_start):
    store = FakeStore()
    artifacts = FakeArtifacts()
    store.parent = parent_record().model_copy(
        update={
            "status": ComparisonRunLifecycleStatus.FAILED,
            "aggregation_status": ComparisonRunAggregationStatus.FAILED,
            "coordinator_invocation_id": "coordinator-0",
            "error_code": "report_coordination_failed",
            "error_summary": "TimeoutError",
            "started_at": previous_start,
            "completed_at": NOW + timedelta(minutes=10),
        }
    )
    replaced = []
    replace_report = store.replace_report

    def record_replace(record):
        replaced.append(record)
        return replace_report(record)

    store.replace_report = record_replace

    _coordinate(store=store, artifacts=artifacts, invoker=ConcurrentInvoker(artifacts))

    claimed = replaced[0]
    assert claimed.status is ComparisonRunLifecycleStatus.RUNNING
    assert claimed.aggregation_status is ComparisonRunAggregationStatus.RUNNING
    assert claimed.coordinator_invocation_id == "coordinator-1"
    assert claimed.error_code is None
    assert claimed.error_summary is None
    assert claimed.started_at == (previous_start or CLAIMED_AT)
    assert claimed.updated_at == CLAIMED_AT
    assert claimed.completed_at is None
    assert store.parent.status is ComparisonRunLifecycleStatus.SUCCEEDED


@pytest.mark.parametrize(
    "status",
    [
        ComparisonRunLifecycleStatus.RUNNING,
        ComparisonRunLifecycleStatus.SUCCEEDED,
        ComparisonRunLifecycleStatus.SKIPPED,
    ],
)
def test_claimed_or_finished_parent_is_deduplicated(status):
    store = FakeStore()
    existing = parent_record().model_copy(
        update={"status": status, "error_code": "skipped"}
    )
    if status is ComparisonRunLifecycleStatus.SUCCEEDED:
        existing = existing.model_copy(
            update={
                "aggregation_status": ComparisonRunAggregationStatus.SUCCEEDED,
                "aggregate_output_uri": "gs://private/aggregate.json",
                "aggregate_output_sha256": "d" * 64,
                "aggregate_schema_version": 1,
                "completed_at": NOW,
            }
        )
    store.parent = existing
    invoker = ConcurrentInvoker(FakeArtifacts())

    result = _coordinate(store=store, invoker=invoker)

    assert result == {
        "deduplicated": True,
        "evaluation_id": str(EVALUATION_ID),
        "status": status.value,
    }
    assert invoker.events == []
    assert store.parent is existing


def test_retained_child_with_a_changed_artifact_fails_the_report():
    report = report_execution_input()
    store = FakeStore()
    artifacts = FakeArtifacts()
    succeeded = _succeeded_child(report.baseline, artifacts)
    store.children[BASELINE_ID] = succeeded
    artifacts.payloads[succeeded.output_uri] = b"changed"
    invoker = ConcurrentInvoker(artifacts)

    with pytest.raises(RuntimeError, match=r"^Stage 12 report coordination failed$"):
        _coordinate(store=store, artifacts=artifacts, invoker=invoker)

    assert invoker.events == []
    assert store.parent.status is ComparisonRunLifecycleStatus.FAILED
    assert store.parent.error_code == "report_coordination_failed"
    _assert_failure_summary(store.parent.error_summary, RETAINED_DIGEST_FAILURE_SUMMARY)
    assert store.children[BASELINE_ID] == succeeded


@pytest.mark.usefixtures("fixed_clock")
def test_dispatch_failure_marks_the_child_and_report_failed():
    store = FakeStore()
    invoker = FailingSpawnInvoker()

    with pytest.raises(RuntimeError) as error:
        _coordinate(store=store, artifacts=FakeArtifacts(), invoker=invoker)

    assert str(error.value) == "Stage 12 report coordination failed"
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True
    assert len(invoker.spawns) == 1
    failed_child = store.children[BASELINE_ID]
    assert failed_child.status is ComparisonRunLifecycleStatus.FAILED
    assert failed_child.modal_invocation_id == f"dispatch-pending-{PLACEHOLDER_ID}"
    assert failed_child.error_code == "simulation_dispatch_failed"
    _assert_failure_summary(failed_child.error_summary, DISPATCH_FAILURE_SUMMARY)
    assert failed_child.started_at == CLAIMED_AT
    assert failed_child.completed_at == CLAIMED_AT
    assert store.children[REFORM_ID].status is ComparisonRunLifecycleStatus.PENDING
    assert store.parent.status is ComparisonRunLifecycleStatus.FAILED
    assert store.parent.aggregation_status is ComparisonRunAggregationStatus.FAILED
    _assert_failure_summary(store.parent.error_summary, DISPATCH_FAILURE_SUMMARY)
    assert store.parent.completed_at == CLAIMED_AT


def test_dispatch_failure_keeps_a_child_that_succeeded_meanwhile():
    report = report_execution_input()
    store = FakeStore()
    artifacts = FakeArtifacts()
    succeeded = _succeeded_child(report.baseline, artifacts)
    invoker = FailingSpawnInvoker(store, succeeded)

    with pytest.raises(RuntimeError, match=r"^Stage 12 report coordination failed$"):
        _coordinate(store=store, artifacts=artifacts, invoker=invoker)

    assert store.children[BASELINE_ID] == succeeded
    _assert_failure_summary(store.parent.error_summary, DISPATCH_FAILURE_SUMMARY)


def test_default_output_plan_resolver_measures_its_own_stages(monkeypatch):
    from policyengine_simulation_executor.stage12_runtime import (
        coordinate_report as coordinate_report_impl,
    )

    store = FakeStore()
    artifacts = FakeArtifacts()
    runtime = TracingRuntime()
    resolved = []

    def resolve(report, *, stage_scope):
        with stage_scope(coordination.Stage.STAGE12_OUTPUT_PLANNING, {"probe": 1}):
            resolved.append(report.evaluation_id)
        return shared_output_plan()

    # Both coordinators plan their outputs in the shared coordination core.
    monkeypatch.setattr(coordination_core, "resolve_report_output_plan", resolve)

    coordinate_report_impl(
        report_execution_input().model_dump(mode="json"),
        invocation_context().model_dump(mode="json"),
        parent_record().model_dump(mode="json"),
        invocation=CoordinatorInvocation(
            application_name=invocation_context().modal_application,
            invocation_id="coordinator-1",
        ),
        dependencies=CoordinatorDependencies(
            store=store,
            artifacts=artifacts,
            invoker=ConcurrentInvoker(artifacts),
            aggregator=lambda **_: aggregate_payload(),
            runtime=runtime,
            # The baseline's stored plan, so planning loads no country model.
            stored_plan_resolver=lambda _simulation: shared_output_plan(),
        ),
    )

    assert resolved == [EVALUATION_ID]
    assert ("operation", "stage12_output_planning", {"probe": 1}) in runtime.events


@pytest.mark.usefixtures("fixed_clock")
def test_successful_coordination_records_every_stage_and_state():
    store = FakeStore()
    artifacts = FakeArtifacts()
    runtime = TracingRuntime()
    aggregated = []

    def aggregate(**values):
        aggregated.append(sorted(values))
        return aggregate_payload({"budget": 1})

    result = _coordinate(
        store=store,
        artifacts=artifacts,
        invoker=ConcurrentInvoker(artifacts),
        aggregator=aggregate,
        runtime=runtime,
    )

    assert aggregated == [
        ["baseline", "reform", "report", "uk_local_authority_metadata"]
    ]
    assert runtime.events == [
        ("span", "stage12_coordinator_claim", {}),
        ("operation", "stage12_coordinator_preparation", {}),
        ("operation", "stage12_output_planning", {"country": "us"}),
        ("operation", "stage12_child_input_planning", {"simulation_role": "baseline"}),
        ("operation", "stage12_child_input_planning", {"simulation_role": "reform"}),
        ("span", "stage12_child_state_create", {}),
        ("span", "stage12_child_dispatch", {"simulation_role": "baseline"}),
        ("capture_context", "", {}),
        ("span", "stage12_child_dispatch", {"simulation_role": "reform"}),
        ("capture_context", "", {}),
        ("span", "stage12_child_wait", {}),
        ("span", "stage12_artifact_read", {}),
        ("span", "stage12_aggregation", {}),
        ("span", "stage12_aggregate_artifact_write", {}),
    ]
    aggregate_artifact = result["artifact"]
    assert result == {
        "contract_version": 1,
        "evaluation_id": str(EVALUATION_ID),
        "aggregate_schema_version": 1,
        "artifact": aggregate_artifact,
        "baseline_artifact_sha256": result["baseline_artifact_sha256"],
        "reform_artifact_sha256": result["reform_artifact_sha256"],
        "bundle": report_execution_input().baseline.bundle.model_dump(mode="json"),
    }
    aggregate_uri = (
        f"gs://private/{invocation_context().artifact_prefix}/reports/aggregate.json"
    )
    assert aggregate_artifact["uri"] == aggregate_uri
    parent = store.parent.model_dump(mode="json")
    expected_parent = parent_record().model_dump(mode="json")
    expected_parent.update(
        {
            "status": "succeeded",
            "aggregation_status": "succeeded",
            "coordinator_invocation_id": "coordinator-1",
            "aggregate_output_uri": aggregate_uri,
            "aggregate_output_sha256": aggregate_artifact["content_sha256"],
            "aggregate_schema_version": 1,
            "started_at": "2026-09-15T01:00:00Z",
            "updated_at": "2026-09-15T01:00:00Z",
            "completed_at": "2026-09-15T01:00:00Z",
        }
    )
    assert parent == expected_parent
    for role, simulation_id in (("baseline", BASELINE_ID), ("reform", REFORM_ID)):
        child = store.children[simulation_id]
        assert child.status is ComparisonRunLifecycleStatus.RUNNING
        assert child.modal_invocation_id == f"call-{role}"
        assert child.started_at == CLAIMED_AT
        assert child.updated_at == CLAIMED_AT
        assert child.simulation_callable == "run_single_simulation_us"


class _ClassNotDeployedError(Exception):
    """Stands in for ``modal.exception.NotFoundError``."""


def _recording_modal(calls: list, *, class_deployed: bool = True) -> object:
    """Stand in for ``modal``, recording each lookup, spawn and restore in ``calls``.

    With ``class_deployed`` False the app has no worker class, as an app
    deployed from a commit from before the classes has none: hydrating the
    class raises the not-found error, and so does spawning its method, since
    Modal resolves a class looked up by name when its method first spawns.
    """
    from types import SimpleNamespace

    def spawn(*spawn_args, **spawn_kwargs):
        calls.append(("spawn", spawn_args, spawn_kwargs))
        return "spawned-call"

    def method_spawn(*spawn_args, **spawn_kwargs):
        spawned = spawn(*spawn_args, **spawn_kwargs)
        if not class_deployed:
            msg = "the app defines no such class"
            raise _ClassNotDeployedError(msg)
        return spawned

    def function_from_name(*args, **kwargs):
        calls.append(("Function.from_name", args, kwargs))
        return SimpleNamespace(spawn=spawn)

    class WorkerClass:
        def hydrate(self):
            calls.append(("Cls.hydrate", (), {}))
            if not class_deployed:
                msg = "the app defines no such class"
                raise _ClassNotDeployedError(msg)
            return self

        def __call__(self):
            return SimpleNamespace(
                run_single_simulation_us=SimpleNamespace(spawn=method_spawn)
            )

    def class_from_name(*args, **kwargs):
        calls.append(("Cls.from_name", args, kwargs))
        return WorkerClass()

    def from_id(invocation_id):
        calls.append(("FunctionCall.from_id", (invocation_id,), {}))
        return "restored-call"

    return SimpleNamespace(
        Cls=SimpleNamespace(from_name=class_from_name),
        Function=SimpleNamespace(from_name=function_from_name),
        FunctionCall=SimpleNamespace(from_id=from_id),
        exception=SimpleNamespace(NotFoundError=_ClassNotDeployedError),
    )


def _spawn_request(dependencies, function_name: str):
    return dependencies.ChildSpawnRequest(
        application_name="application",
        function_name=function_name,
        environment="staging",
        simulation={"role": "baseline"},
        context={"request_id": "request-1"},
        observability_context={"traceparent": "trace"},
    )


def test_modal_child_invoker_spawns_a_worker_through_its_class_and_restores_calls(
    monkeypatch,
):
    from policyengine_simulation_executor.stage12_runtime import dependencies

    calls = []
    fake_modal = _recording_modal(calls)

    def import_modal(module_name):
        assert module_name == "modal"
        return fake_modal

    monkeypatch.setattr(dependencies, "import_module", import_modal)
    invoker = dependencies.ModalChildInvoker()

    spawned = invoker.spawn(_spawn_request(dependencies, "run_single_simulation_us"))
    restored = invoker.restore("call-1")

    # The class's containers restore from a memory snapshot with the models
    # loaded; the context still names the worker by its method.
    assert (spawned, restored) == ("spawned-call", "restored-call")
    assert calls == [
        (
            "Cls.from_name",
            ("application", "SimulationWorkerUS"),
            {"environment_name": "staging"},
        ),
        (
            "spawn",
            ({"role": "baseline"}, {"request_id": "request-1"}),
            {"observability_context": {"traceparent": "trace"}},
        ),
        ("FunctionCall.from_id", ("call-1",), {}),
    ]


def test_modal_child_invoker_fails_the_spawn_when_the_app_has_no_worker_class(
    monkeypatch,
):
    from policyengine_simulation_executor.stage12_runtime import dependencies

    calls = []
    fake_modal = _recording_modal(calls, class_deployed=False)
    monkeypatch.setattr(dependencies, "import_module", lambda _name: fake_modal)

    # An app redeployed in place from a commit from before the classes has
    # only a plain function, which the coordinator never starts.
    with pytest.raises(_ClassNotDeployedError):
        dependencies.ModalChildInvoker().spawn(
            _spawn_request(dependencies, "run_single_simulation_us")
        )

    assert [call[0] for call in calls] == ["Cls.from_name", "spawn"]


def test_modal_child_invoker_spawns_a_callable_without_a_class_as_a_function(
    monkeypatch,
):
    from policyengine_simulation_executor.stage12_runtime import dependencies

    calls = []
    fake_modal = _recording_modal(calls)
    monkeypatch.setattr(dependencies, "import_module", lambda _name: fake_modal)

    dependencies.ModalChildInvoker().spawn(
        _spawn_request(dependencies, "a_function_of_another_kind")
    )

    assert calls[0] == (
        "Function.from_name",
        ("application", "a_function_of_another_kind"),
        {"environment_name": "staging"},
    )


def _shadow_run(store, artifacts, invoker, runtime=None):
    context = invocation_context().model_copy(
        update={"production_function_call_id": "production-job-1"}
    )
    parent = parent_record().model_copy(
        update={
            "production_identity": "production-job-1",
            "incumbent_execution_id": "production-job-1",
            "comparison_status": ResultComparisonStatus.PENDING,
        }
    )
    return _coordinate(
        context,
        parent,
        store=store,
        artifacts=artifacts,
        invoker=invoker,
        aggregator=lambda **_: aggregate_payload({"budget": {"total": 100.0}}),
        runtime=runtime,
    )


def test_shadow_comparison_logs_its_outcome_and_times_its_stage(caplog):
    import logging

    store = FakeStore()
    artifacts = FakeArtifacts()
    runtime = TracingRuntime()
    invoker = ConcurrentInvoker(
        artifacts, production_result={"budget": {"total": 100.0}}
    )

    with caplog.at_level(logging.INFO):
        _shadow_run(store, artifacts, invoker, runtime)

    assert runtime.events[-1] == ("span", "stage12_result_comparison", {})
    assert all(name.startswith("stage12_") for _kind, name, _ in runtime.events if name)
    [record] = [
        item
        for item in caplog.records
        if item.getMessage() == "stage12_result_comparison_completed"
    ]
    assert record.name == "policyengine_simulation_executor.stage12_runtime.comparison"
    assert record.levelno == logging.INFO
    assert record.evaluation_id == str(EVALUATION_ID)
    assert record.production_job_id == "production-job-1"
    assert record.comparison_status == "matched"
    assert record.difference_count == 0
    # The observability runtime's log handler emits only these.
    assert set(record.policyengine_attributes) == {
        "evaluation_id",
        "production_job_id",
        "comparison_status",
        "difference_count",
        "production_result_sha256",
        "stage12_result_sha256",
    }
    assert store.parent.comparison_status is ResultComparisonStatus.MATCHED


def test_comparison_state_update_failure_is_logged_without_values(caplog):
    import logging

    store = FakeStore()
    artifacts = FakeArtifacts()
    invoker = ConcurrentInvoker(artifacts, production_result="not-an-object")

    def unavailable_report(_evaluation_id):
        msg = "database unavailable with sensitive detail"
        raise ConnectionError(msg)

    store.get_report = unavailable_report

    with caplog.at_level(logging.INFO):
        result = _shadow_run(store, artifacts, invoker)

    assert result["evaluation_id"] == str(EVALUATION_ID)
    assert store.parent.status is ComparisonRunLifecycleStatus.SUCCEEDED
    assert store.parent.comparison_status is ResultComparisonStatus.RUNNING
    state_record, failure_record = [
        item
        for item in caplog.records
        if item.getMessage()
        in {
            "stage12_result_comparison_state_update_failed",
            "stage12_result_comparison_failed",
        }
    ]
    assert state_record.getMessage() == "stage12_result_comparison_state_update_failed"
    assert state_record.levelno == logging.ERROR
    assert state_record.exc_info is not None
    assert state_record.evaluation_id == str(EVALUATION_ID)
    assert state_record.production_job_id == "production-job-1"
    assert failure_record.getMessage() == "stage12_result_comparison_failed"
    assert failure_record.levelno == logging.ERROR
    assert failure_record.exc_info is None
    assert failure_record.error_type == "ValidationError"
    # The observability runtime's log handler emits only these.
    assert state_record.policyengine_attributes == {
        "evaluation_id": str(EVALUATION_ID),
        "production_job_id": "production-job-1",
    }
    assert failure_record.policyengine_attributes == {
        "evaluation_id": str(EVALUATION_ID),
        "production_job_id": "production-job-1",
        "error_type": "ValidationError",
    }
