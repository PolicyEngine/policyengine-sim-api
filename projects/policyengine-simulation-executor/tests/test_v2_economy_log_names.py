"""Checks of the names API v2's economy functions log under.

The coordinator, the simulation workers and the US region-group worker each
log under their own service name and role, and their call's operation names
the runner. A failure cause that telemetry refuses is logged by name.
"""

from __future__ import annotations

import logging

import pytest
from conftest import NoOpObservabilityRuntime
from policyengine_simulation_executor.stage12_runtime.failure_causes import (
    record_failure_cause,
)
from test_stage12_modal_app import RecordingRuntime, _invoke, _load


@pytest.mark.parametrize(
    ("function_name", "service_name", "service_role", "operation_name"),
    [
        (
            "run_single_simulation_us",
            "policyengine-v2-economy-us-worker",
            "v2_economy_simulation_worker",
            "v2_economy_simulation_execution",
        ),
        (
            "run_single_simulation_uk",
            "policyengine-v2-economy-uk-worker",
            "v2_economy_simulation_worker",
            "v2_economy_simulation_execution",
        ),
        (
            "run_single_simulation_segment_us",
            "policyengine-v2-economy-us-segment-worker",
            "v2_economy_segment_worker",
            "v2_economy_segment_execution",
        ),
        (
            "coordinate_report",
            "policyengine-v2-economy-coordinator",
            "v2_economy_coordinator",
            "v2_economy_coordinator_execution",
        ),
    ],
)
def test_each_economy_function_logs_under_its_v2_economy_names(
    monkeypatch,
    function_name: str,
    service_name: str,
    service_role: str,
    operation_name: str,
) -> None:
    module = _load(monkeypatch)
    runtime = RecordingRuntime()
    built: list[dict] = []

    def build_runtime(**options):
        built.append(options)
        return runtime

    monkeypatch.setattr(module, "init_process_observability", build_runtime)

    _invoke(monkeypatch, module, function_name, lambda *_, **__: {"ok": True})

    names = [(options["service_name"], options["service_role"]) for options in built]
    assert names == [(service_name, service_role)]
    [operation] = runtime.operations
    assert operation["name"] == operation_name
    assert operation["attributes"]["runner_name"] == "v2"


def test_a_failure_cause_telemetry_refuses_is_logged_by_its_v2_economy_name(
    caplog,
) -> None:
    class RefusingRuntime(NoOpObservabilityRuntime):
        def record_exception(self, *_args, **_kwargs):
            msg = "telemetry exporter is closed"
            raise RuntimeError(msg)

    with caplog.at_level(logging.WARNING):
        record_failure_cause(
            RefusingRuntime(), ValueError("bad input"), "ValueError: bad input"
        )

    assert [record.getMessage() for record in caplog.records] == [
        "v2_economy_failure_cause_not_recorded"
    ]
