"""Recording the extra calculation of a household run a household function is given.

An extra calculation calculates other variables of a household report's
simulation run, or its household across axes, under the run's household,
policy, dynamic, year and versions. The simulation service inserts it
pending with no Modal call, starts a household function with its ID and its
household contract request, then records the call's ID on it. The function
claims the calculation under its own Modal call ID, calculates the request,
and records the outcome, as the Modal worker role: the
``HouseholdExecutionResult`` as the calculation's result, or the
``HouseholdExecutionFailure``'s one-line summary as its error. A calculation
another call holds, or one already finished, is not calculated again. As for
a household job, a pre-emption records nothing, since Modal runs the call
again under the same call ID, and any other error or Modal's cancellation
fails the calculation with a generic summary.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionFailure,
    HouseholdExecutionRequest,
)

from .failure_recording import persist_failure_record
from .household_job_recording import (
    household_failure_summary,
    unexpected_failure_summary,
)
from .household_report_recording import household_report_run_store

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_persistence.worker_stores import RunStatus, RunWrite

    from .household_report_recording import HouseholdCalculation

logger = logging.getLogger(__name__)


class HouseholdRunCalculationWriter(Protocol):
    """An extra calculation's writes; ``HouseholdReportRunStore`` implements them.

    Each write is conditional on the calculation's status and recorded Modal
    call, and returns whether it changed the calculation, and its status
    afterwards.
    """

    def claim_household_run_calculation(
        self, calculation_id: UUID, *, modal_call_id: str, claimed_at: datetime
    ) -> RunWrite:
        """Mark a pending or running calculation that records no other call running."""
        ...

    def complete_household_run_calculation(
        self,
        calculation_id: UUID,
        *,
        modal_call_id: str,
        result: Mapping[str, Any],
        completed_at: datetime,
    ) -> RunWrite:
        """Mark the calculation succeeded with ``result`` while this call holds it."""
        ...

    def fail_household_run_calculation(
        self,
        calculation_id: UUID,
        *,
        modal_call_id: str,
        error_message: str,
        failed_at: datetime,
    ) -> RunWrite:
        """Mark the calculation failed while ``modal_call_id`` holds it."""
        ...


@dataclass(frozen=True)
class _CalculationCall:
    """A household function's writes to the calculation it is given, under its call."""

    writer: HouseholdRunCalculationWriter
    calculation_id: UUID
    modal_call_id: str

    def claim(self) -> RunWrite:
        """Mark the calculation running under this call, unless another holds it."""
        return self.writer.claim_household_run_calculation(
            self.calculation_id,
            modal_call_id=self.modal_call_id,
            claimed_at=datetime.now(UTC),
        )

    def complete(self, result: Mapping[str, Any]) -> RunWrite:
        """Mark the calculation succeeded with its result document."""
        return self.writer.complete_household_run_calculation(
            self.calculation_id,
            modal_call_id=self.modal_call_id,
            result=result,
            completed_at=datetime.now(UTC),
        )

    def fail(self, error_message: str) -> RunWrite:
        """Mark the calculation failed with its one-line summary."""
        return self.writer.fail_household_run_calculation(
            self.calculation_id,
            modal_call_id=self.modal_call_id,
            error_message=error_message,
            failed_at=datetime.now(UTC),
        )

    def fail_quietly(
        self, error_message: str, *, runtime: ObservabilityRuntime | None
    ) -> None:
        """Fail the calculation, logging rather than raising a failed write."""
        persist_failure_record(
            partial(self.fail, error_message),
            runtime=runtime,
            failure_scope="household_run_calculation",
        )


def run_household_run_calculation(  # noqa: PLR0913  # the calculation, its payload and the call's seams
    calculation_id: UUID,
    payload: Mapping[str, Any],
    calculate: HouseholdCalculation,
    *,
    modal_call_id: str | None,
    runtime: ObservabilityRuntime | None = None,
    writer: HouseholdRunCalculationWriter | None = None,
) -> dict[str, Any]:
    """Claim the calculation, calculate ``payload`` with ``calculate``, record it.

    ``payload`` is the calculation's ``HouseholdExecutionRequest`` as JSON,
    whose ``calculation_id`` is the calculation's. Returns the outcome as
    JSON, or, for a calculation another call holds or one already finished,
    a summary of it without calculating. ``writer`` defaults to the store the
    Modal worker role's database URL names. Once the call holds the
    calculation, a payload the contract refuses or that names another
    calculation (ValueError), any other error, or Modal's cancellation fails
    it with a generic summary, then propagates; a pre-emption doesn't. Raises
    RuntimeError, before any write, when ``modal_call_id`` is None.
    """
    if modal_call_id is None:
        msg = "Modal household function call identifier is unavailable"
        raise RuntimeError(msg)
    call = _CalculationCall(
        writer=writer or household_report_run_store(runtime),
        calculation_id=calculation_id,
        modal_call_id=modal_call_id,
    )
    try:
        claimed = call.claim()
        if not claimed.changed:
            return _calculation_summary(calculation_id, claimed.status)
        outcome = calculate(_calculation_request(payload, calculation_id))
        document = outcome.model_dump(mode="json")
        if isinstance(outcome, HouseholdExecutionFailure):
            recorded = call.fail(household_failure_summary(outcome))
        else:
            recorded = call.complete(document)
    except KeyboardInterrupt:
        # Pre-emption: Modal runs the call again, and it resumes this claim.
        raise
    except BaseException as error:
        call.fail_quietly(unexpected_failure_summary(error), runtime=runtime)
        raise
    if not recorded.changed:
        logger.warning(
            "Household run calculation %s was %s before its outcome was recorded",
            calculation_id,
            recorded.status.value,
        )
    return document


def _calculation_request(
    payload: Mapping[str, Any], calculation_id: UUID
) -> HouseholdExecutionRequest:
    """Return the payload's request; raise ValueError for one of another calculation.

    A payload the contract refuses raises its ValidationError, a ValueError.
    """
    request = HouseholdExecutionRequest.model_validate(payload)
    if request.calculation_id != calculation_id:
        msg = (
            f"The payload names another calculation, {request.calculation_id}, "
            f"than the call's, {calculation_id}"
        )
        raise ValueError(msg)
    return request


def _calculation_summary(calculation_id: UUID, status: RunStatus) -> dict[str, Any]:
    return {
        "deduplicated": True,
        "household_run_calculation_id": str(calculation_id),
        "status": status.value,
    }
