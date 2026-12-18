"""Characterization tests for a Stage 12 report run's stages and Modal calls."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext

import pytest
from policyengine_simulation_executor.stage12_runtime import (
    CoordinatorDependencies,
    CoordinatorInvocation,
    coordination_core,
)
from policyengine_simulation_observability.stages import Stage
from policyengine_stage12_persistence import RunStatus
from stage12_fake_report_runs import (
    REPORT_RUN_ID,
    FakeReportRuns,
    economy_aggregate,
    report_run_context,
    report_run_input,
)
from stage12_fake_stores import FakeArtifacts
from stage12_run_worker_support import RunWorkerInvoker
from stage12_runtime_support import coordinate_report, shared_output_plan

COORDINATOR_CALL_ID = "fc-coordinator"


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


def test_default_output_plan_resolver_measures_its_own_stages(monkeypatch):
    from policyengine_simulation_executor.stage12_runtime import (
        coordinate_report as coordinate_report_impl,
    )

    report_runs, artifacts = FakeReportRuns(), FakeArtifacts()
    invoker = RunWorkerInvoker(report_runs, artifacts)
    runtime = TracingRuntime()
    resolved = []

    def resolve(report, *, stage_scope):
        with stage_scope(Stage.STAGE12_OUTPUT_PLANNING, {"probe": 1}):
            resolved.append(report.evaluation_id)
        return shared_output_plan()

    # The coordinator plans its outputs in the coordination core.
    monkeypatch.setattr(coordination_core, "resolve_report_output_plan", resolve)

    try:
        coordinate_report_impl(
            report_run_input().model_dump(mode="json"),
            report_run_context().model_dump(mode="json"),
            invocation=CoordinatorInvocation(
                application_name=report_run_context().modal_application,
                invocation_id=COORDINATOR_CALL_ID,
            ),
            dependencies=CoordinatorDependencies(
                artifacts=artifacts,
                invoker=invoker,
                aggregator=economy_aggregate,
                runtime=runtime,
                report_runs=report_runs,
                # Each simulation's stored plan, so planning loads no country
                # model.
                stored_plan_resolver=lambda _simulation: shared_output_plan(),
            ),
        )
    finally:
        invoker.executor.shutdown(wait=True)

    assert resolved == [REPORT_RUN_ID]
    assert ("operation", "v2_economy_output_planning", {"probe": 1}) in runtime.events


def test_successful_coordination_records_every_stage_and_state():
    report_runs, artifacts = FakeReportRuns(), FakeArtifacts()
    invoker = RunWorkerInvoker(report_runs, artifacts)
    runtime = TracingRuntime()
    aggregated = []

    def aggregate(**values):
        aggregated.append(sorted(values))
        return economy_aggregate(**values)

    context = report_run_context()
    try:
        result = coordinate_report(
            report_run_input().model_dump(mode="json"),
            context.model_dump(mode="json"),
            application_name=context.modal_application,
            coordinator_invocation_id=COORDINATOR_CALL_ID,
            artifacts=artifacts,
            invoker=invoker,
            aggregator=aggregate,
            report_runs=report_runs,
            runtime=runtime,
        )
    finally:
        invoker.executor.shutdown(wait=True)

    assert aggregated == [
        ["baseline", "reform", "report", "uk_local_authority_metadata"]
    ]
    # The workers start before the coordinator plans the report, and no
    # stage writes a file of the report's own.
    assert runtime.events == [
        ("span", "v2_economy_coordinator_claim", {}),
        ("span", "v2_economy_child_dispatch", {"simulation_role": "baseline"}),
        ("capture_context", "", {}),
        ("span", "v2_economy_child_dispatch", {"simulation_role": "reform"}),
        ("capture_context", "", {}),
        ("operation", "v2_economy_coordinator_preparation", {}),
        ("operation", "v2_economy_output_planning", {"country": "us"}),
        (
            "operation",
            "v2_economy_child_input_planning",
            {"simulation_role": "baseline"},
        ),
        ("operation", "v2_economy_child_input_planning", {"simulation_role": "reform"}),
        ("span", "v2_economy_child_wait", {}),
        ("span", "v2_economy_artifact_read", {}),
        ("span", "v2_economy_aggregation", {}),
    ]
    assert result == {"report_run_id": str(REPORT_RUN_ID), "status": "succeeded"}
    assert report_runs.report_runs[REPORT_RUN_ID].status is RunStatus.SUCCEEDED


class _ClassNotDeployedError(Exception):
    """Stands in for ``modal.exception.NotFoundError``."""


def _recording_modal(calls: list, *, class_deployed: bool = True) -> object:
    """Stand in for ``modal``, recording each lookup, spawn and restore in ``calls``.

    With ``class_deployed`` False the app has no worker class, as an app
    deployed from a commit from before the classes has none, so spawning its
    method raises the not-found error: Modal resolves a class looked up by
    name when its method first spawns.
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
