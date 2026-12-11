"""The v2 household functions' calls that name an extra calculation (D2 · 3b).

A household function called with ``household_run_calculation_id`` claims
that extra calculation of a household report run's simulation run and
records its outcome on it (``stage12_runtime.run_household_run_calculation``),
in one operation naming the row. A call names at most one of a household
job, a report run and an extra calculation.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from test_stage12_modal_app import (
    OPERATION_RECORD_KEYS,
    RecordingRuntime,
    _household_payload,
    _load,
    _modal_callable,
    _observability_context,
    _record_exit_handlers,
    _refuse_household_jobs,
)

HOUSEHOLD_RUN_CALCULATION_ID = "00000000-0000-4000-8000-00000000a003"


@pytest.mark.parametrize("country", ["us", "uk"])
def test_household_functions_record_the_extra_calculation_their_call_names(
    monkeypatch, country
) -> None:
    from policyengine_simulation_contract.household_execution import (
        HouseholdExecutionRequest,
    )
    from policyengine_simulation_executor import (
        household_calculation,
        stage12_runtime,
    )

    module = _load(monkeypatch)
    runtime = RecordingRuntime()
    monkeypatch.setattr(module, "init_process_observability", lambda **_: runtime)
    exit_handlers = _record_exit_handlers(monkeypatch)
    monkeypatch.setattr(
        module.modal,
        "current_function_call_id",
        lambda: "fc-extra-calculation",
        raising=False,
    )
    _refuse_household_jobs(monkeypatch)
    calculated: list[dict] = []
    recorded: list[dict] = []

    def calculate(request, **keywords):
        calculated.append({"request": request, **keywords})
        return request.calculation_id

    def run_household_run_calculation(
        calculation_id, payload, calculate_request, **keywords
    ):
        recorded.append(
            {"calculation_id": calculation_id, "payload": payload, **keywords}
        )
        request = HouseholdExecutionRequest.model_validate(payload)
        return {"status": "succeeded", "outcome": str(calculate_request(request))}

    monkeypatch.setattr(household_calculation, "calculate_household", calculate)
    monkeypatch.setattr(
        stage12_runtime, "run_household_run_calculation", run_household_run_calculation
    )

    result = _modal_callable(module, f"calculate_household_{country}")(
        _household_payload(country),
        observability_context=_observability_context(),
        household_run_calculation_id=HOUSEHOLD_RUN_CALCULATION_ID,
    )

    assert result == {
        "status": "succeeded",
        "outcome": "00000000-0000-4000-8000-0000000000c1",
    }
    (calculation,) = recorded
    assert calculation == {
        "calculation_id": UUID(HOUSEHOLD_RUN_CALCULATION_ID),
        # The recording code validates the payload once it holds the row.
        "payload": _household_payload(country),
        "modal_call_id": "fc-extra-calculation",
        "runtime": runtime,
    }
    (call,) = calculated
    assert call["required_country"] == country
    (operation,) = runtime.operations
    assert operation["name"] == "v2_household_execution"
    assert {key: operation["attributes"][key] for key in OPERATION_RECORD_KEYS} == {
        "database_table": "household_run_calculations",
        "database_row_id": HOUSEHOLD_RUN_CALCULATION_ID,
        "modal_call_id": "fc-extra-calculation",
    }
    # The container's runtime stays open for its next call.
    assert runtime.shutdown_calls == 0
    assert exit_handlers == [runtime.shutdown]


@pytest.mark.parametrize(
    "records",
    [
        {"household_job_id": "00000000-0000-4000-8000-00000000a001"},
        {"household_report_run_id": "00000000-0000-4000-8000-00000000a002"},
    ],
    ids=["job", "report-run"],
)
def test_a_household_function_refuses_an_extra_calculation_beside_another_row(
    monkeypatch, records
) -> None:
    # Imported first: its imports register their own exit handlers once.
    from policyengine_simulation_executor import household_calculation  # noqa: F401

    module = _load(monkeypatch)
    runtime = RecordingRuntime()
    monkeypatch.setattr(module, "init_process_observability", lambda **_: runtime)
    exit_handlers = _record_exit_handlers(monkeypatch)

    with pytest.raises(ValueError, match="at most one of"):
        _modal_callable(module, "calculate_household_us")(
            _household_payload("us"),
            household_run_calculation_id=HOUSEHOLD_RUN_CALCULATION_ID,
            **records,
        )
    assert runtime.shutdown_calls == 0
    assert exit_handlers == [runtime.shutdown]
