"""A household function records the extra calculation of a household run it is given.

The simulation service inserts an extra calculation of a household report's
simulation run pending, and starts a household function with its ID and its
household contract request. The function claims the calculation under its
Modal call ID, calculates the request, and records the calculated household
as its result, or the failure's one-line summary. A calculation another call
holds, or one already finished, is not calculated again. Modal pre-empts a
call with SIGINT, which a synchronous function receives as
``KeyboardInterrupt``, and runs it again under the same call ID, so a
pre-emption records nothing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import pytest
from policyengine_simulation_contract.household_execution import (
    HouseholdCalculationError,
    HouseholdExecutionFailure,
    HouseholdExecutionRequest,
    HouseholdExecutionResult,
    HouseholdWorkerIdentity,
)
from policyengine_simulation_executor.run_execution import (
    household_run_calculation_recording,
)
from policyengine_simulation_persistence.worker_stores import RunStatus, RunWrite

CALCULATION_ID = UUID("00000000-0000-4000-8000-0000000000e1")
OTHER_CALCULATION_ID = UUID("00000000-0000-4000-8000-0000000000e2")
CALL_ID = "fc-extra-calculation"
WORKER = HouseholdWorkerIdentity(
    application_name="policyengine-simulation-v2-py6-17-1",
    function_name="calculate_household_us",
)
BUNDLE = {
    "policyengine_version": "6.17.1",
    "core_package_version": "3.33.0",
    "country_package_name": "policyengine-us",
    "country_package_version": "1.764.6",
    "bundle_manifest_sha256": "a" * 64,
}
CHANGED = {
    "running": RunWrite(changed=True, status=RunStatus.RUNNING),
    "succeeded": RunWrite(changed=True, status=RunStatus.SUCCEEDED),
    "failed": RunWrite(changed=True, status=RunStatus.FAILED),
}


def _payload(calculation_id: UUID = CALCULATION_ID) -> dict[str, Any]:
    return {
        "calculation_id": str(calculation_id),
        "country": "us",
        "year": "2026",
        "household": {
            "people": {"you": {"age": {"2026": 40}}},
            "axes": [
                [{"name": "employment_income", "count": 3, "min": 0, "max": 60_000}]
            ],
        },
        "policy": {"parameters": {}},
        "variables": ["marginal_tax_rate"],
        "bundle": BUNDLE,
    }


def _succeeded(request: HouseholdExecutionRequest) -> HouseholdExecutionResult:
    return HouseholdExecutionResult.model_validate(
        {
            "calculation_id": str(request.calculation_id),
            "output": {
                "country": "us",
                "bundle": BUNDLE,
                "household": {"people": {"you": {"age": {"2026": 40}}}},
            },
            "worker": WORKER.model_dump(),
        }
    )


def _failed(request: HouseholdExecutionRequest) -> HouseholdExecutionFailure:
    return HouseholdExecutionFailure(
        calculation_id=request.calculation_id,
        error=HouseholdCalculationError(
            code="invalid_inputs", message="Unrecognized\nvariable: x"
        ),
        worker=WORKER,
    )


@dataclass
class FakeCalculationWrites:
    """Records each write; a test sets what the claim returns or raises."""

    claim: RunWrite = CHANGED["running"]
    claim_error: Exception | None = None
    writes: list[dict[str, Any]] = field(default_factory=list)

    def claim_household_run_calculation(
        self, calculation_id, *, modal_call_id, claimed_at
    ):
        self.writes.append(
            {"write": "claim", "id": calculation_id, "call": modal_call_id}
        )
        if self.claim_error is not None:
            raise self.claim_error
        return self.claim

    def complete_household_run_calculation(
        self, calculation_id, *, modal_call_id, result, completed_at
    ):
        self.writes.append(
            {
                "write": "complete",
                "id": calculation_id,
                "call": modal_call_id,
                "result": result,
            }
        )
        return CHANGED["succeeded"]

    def fail_household_run_calculation(
        self, calculation_id, *, modal_call_id, error_message, failed_at
    ):
        self.writes.append(
            {
                "write": "fail",
                "id": calculation_id,
                "call": modal_call_id,
                "error_message": error_message,
            }
        )
        return CHANGED["failed"]

    @property
    def kinds(self) -> list[str]:
        return [write["write"] for write in self.writes]


def _run(writes, calculate, *, payload=None, modal_call_id=CALL_ID):
    return household_run_calculation_recording.run_household_run_calculation(
        CALCULATION_ID,
        payload or _payload(),
        calculate,
        modal_call_id=modal_call_id,
        writer=writes,
    )


def test_a_calculation_is_claimed_calculated_and_its_result_recorded() -> None:
    writes = FakeCalculationWrites()
    calculated: list[HouseholdExecutionRequest] = []

    def calculate(request: HouseholdExecutionRequest) -> HouseholdExecutionResult:
        calculated.append(request)
        return _succeeded(request)

    answer = _run(writes, calculate)

    (request,) = calculated
    assert request == HouseholdExecutionRequest.model_validate(_payload())
    document = _succeeded(request).model_dump(mode="json")
    assert writes.writes == [
        {"write": "claim", "id": CALCULATION_ID, "call": CALL_ID},
        {
            "write": "complete",
            "id": CALCULATION_ID,
            "call": CALL_ID,
            "result": document,
        },
    ]
    assert answer == document


def test_a_failed_calculation_records_its_one_line_summary() -> None:
    """The row's result is set only when it succeeded, so the summary is all."""
    writes = FakeCalculationWrites()

    answer = _run(writes, _failed)

    assert writes.kinds == ["claim", "fail"]
    assert writes.writes[1]["error_message"] == (
        "invalid_inputs: Unrecognized variable: x"
    )
    assert answer["status"] == "failed"


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.SUCCEEDED])
def test_a_calculation_another_call_holds_or_that_finished_is_not_calculated(
    status: RunStatus,
) -> None:
    writes = FakeCalculationWrites(claim=RunWrite(changed=False, status=status))

    def calculate(request: HouseholdExecutionRequest) -> HouseholdExecutionResult:
        msg = "a calculation this call doesn't hold was calculated"
        raise AssertionError(msg)

    answer = _run(writes, calculate)

    assert writes.kinds == ["claim"]
    assert answer == {
        "deduplicated": True,
        "household_run_calculation_id": str(CALCULATION_ID),
        "status": status.value,
    }


def test_a_payload_for_another_calculation_fails_the_one_it_claimed() -> None:
    writes = FakeCalculationWrites()

    with pytest.raises(ValueError, match="another calculation"):
        _run(writes, _succeeded, payload=_payload(OTHER_CALCULATION_ID))

    assert writes.kinds == ["claim", "fail"]
    assert writes.writes[1]["error_message"] == (
        "household_function_error: The household function raised ValueError."
    )


def test_a_payload_the_contract_refuses_fails_the_calculation_it_claimed() -> None:
    writes = FakeCalculationWrites()
    payload = {**_payload(), "variables": ["age", "age"]}

    with pytest.raises(ValueError, match="distinct"):
        _run(writes, _succeeded, payload=payload)

    assert writes.kinds == ["claim", "fail"]


def test_an_unexpected_error_fails_the_calculation_then_propagates() -> None:
    writes = FakeCalculationWrites()

    def calculate(request: HouseholdExecutionRequest) -> HouseholdExecutionResult:
        msg = "out of memory"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="out of memory"):
        _run(writes, calculate)

    assert writes.kinds == ["claim", "fail"]
    assert writes.writes[1]["error_message"] == (
        "household_function_error: The household function raised RuntimeError."
    )


def test_a_preemption_records_nothing_and_propagates() -> None:
    writes = FakeCalculationWrites()

    def calculate(request: HouseholdExecutionRequest) -> HouseholdExecutionResult:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _run(writes, calculate)

    assert writes.kinds == ["claim"]


def test_a_call_without_a_modal_call_id_writes_nothing() -> None:
    writes = FakeCalculationWrites()

    with pytest.raises(RuntimeError, match="call identifier"):
        _run(writes, _succeeded, modal_call_id=None)

    assert writes.writes == []
