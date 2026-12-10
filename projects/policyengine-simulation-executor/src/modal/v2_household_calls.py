"""One v2 household call: what it calculates and where it records it.

``calculate_household_us`` and ``calculate_household_uk`` in
``src/modal/v2_app.py``, as ``HouseholdWorkerUS`` and ``HouseholdWorkerUK``
methods and as plain functions, pass each call here with their container's
observability runtime and call counter, their application's name and the
call's Modal call ID.
A call names at most one row: a household job, a household report run or an
extra calculation of a household run. It claims that row, then calculates and
records the outcome on it; a call that names none calculates without a
database.

This module takes the Modal call ID as an argument and doesn't import
``modal``: tests load ``v2_app`` again with a new stand-in ``modal`` module
each time, and a module imported once would keep the first one.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from policyengine_simulation_contract.household_execution import (
    household_callable_name,
)
from policyengine_simulation_executor import stage12_runtime
from policyengine_simulation_observability.stages import V2_HOUSEHOLD_STAGES, Stage
from policyengine_simulation_observability.telemetry import (
    normalize_observability_context,
)

if TYPE_CHECKING:
    from policyengine_observability import ObservabilityRuntime
    from policyengine_simulation_contract.household_execution import (
        HouseholdExecutionFailure,
        HouseholdExecutionRequest,
        HouseholdExecutionResult,
    )
    from policyengine_simulation_contract.stage12_bundle import CountryId
    from src.modal.container_calls import ContainerCalls


def run_household_call(  # noqa: PLR0913  # the country, the payload, the call's runtime, counter, app and ID, and each row a call may name
    country: CountryId,
    payload: dict,
    *,
    runtime: ObservabilityRuntime,
    application_name: str,
    modal_call_id: str | None,
    container_calls: ContainerCalls,
    observability_context: dict | None,
    household_job_id: str | None,
    household_report_run_id: str | None = None,
    household_run_calculation_id: str | None = None,
) -> dict:
    """Calculate one household request for ``country`` and return its outcome.

    The outcome is a ``HouseholdExecutionResult`` or ``HouseholdExecutionFailure``
    as JSON. Raises for a malformed request or a request for another country.
    With ``household_job_id``, the call claims that household job under
    ``modal_call_id`` and records the outcome on it, or returns the job's
    status without calculating when another call holds it or it has finished
    (``stage12_runtime.run_household_job``). With ``household_report_run_id``,
    ``payload`` is a ``HouseholdReportRunCalculation``: the call claims the
    report run and each side's simulation run it can, calculates and records
    those sides, waits for a side another call holds, and returns the runs'
    statuses (``stage12_runtime.run_household_report``). With
    ``household_run_calculation_id``, the call claims that extra calculation
    of a household run and records the outcome on it, as for a household
    job (``stage12_runtime.run_household_run_calculation``). A call names at
    most one of the three; without any, the call touches no database. The
    call uses ``runtime`` and leaves it open. Before anything else, the
    call's operation records how its container started and the call's number
    in that container, from ``container_calls``.
    """
    from policyengine_simulation_contract.household_execution import (  # noqa: PLC0415  # Modal function body: loaded in the worker container, not at deploy time
        HouseholdExecutionRequest,
        HouseholdWorkerIdentity,
    )
    from policyengine_simulation_executor import (  # noqa: PLC0415  # Modal function body: loaded in the worker container, not at deploy time
        household_calculation,
    )

    def calculate_request(
        request: HouseholdExecutionRequest,
    ) -> HouseholdExecutionResult | HouseholdExecutionFailure:
        return household_calculation.calculate_household(
            request,
            worker=HouseholdWorkerIdentity(
                application_name=application_name,
                function_name=household_callable_name(country),
            ),
            required_country=country,
            dependencies=household_calculation.HouseholdCalculationDependencies(
                runtime=runtime
            ),
        )

    def calculate() -> HouseholdExecutionResult | HouseholdExecutionFailure:
        return calculate_request(HouseholdExecutionRequest.model_validate(payload))

    row_ids = [household_job_id, household_report_run_id, household_run_calculation_id]
    if sum(row_id is not None for row_id in row_ids) > 1:
        msg = "a household call names at most one of a job, report run or calculation"
        raise ValueError(msg)
    propagated = normalize_observability_context(observability_context)
    # A household report run is a ``report_runs`` row.
    if household_report_run_id is not None:
        table, row_id = "report_runs", household_report_run_id
    elif household_run_calculation_id is not None:
        table, row_id = "household_run_calculations", household_run_calculation_id
    else:
        table, row_id = "household_jobs", household_job_id
    record_attributes = stage12_runtime.operation_record_attributes(
        table, stage12_runtime.row_id_or_none(row_id), modal_call_id
    )
    result = None
    with runtime.operation(
        V2_HOUSEHOLD_STAGES.name(Stage.V2_HOUSEHOLD_EXECUTION),
        attributes={"country": country, **record_attributes},
        remote_context=propagated,
    ):
        container_calls.set_call_attributes(runtime)
        if household_report_run_id is not None:
            # The recording code validates the payload once it holds
            # the report run, so a refused payload fails the run.
            result = stage12_runtime.run_household_report(
                UUID(household_report_run_id),
                payload,
                calculate_request,
                modal_call_id=modal_call_id,
                runtime=runtime,
            )
        elif household_run_calculation_id is not None:
            # As for a report run, the payload is validated once the call
            # holds the calculation.
            result = stage12_runtime.run_household_run_calculation(
                UUID(household_run_calculation_id),
                payload,
                calculate_request,
                modal_call_id=modal_call_id,
                runtime=runtime,
            )
        elif household_job_id is None:
            result = calculate().model_dump(mode="json")
        else:
            result = stage12_runtime.run_household_job(
                UUID(household_job_id),
                calculate,
                modal_call_id=modal_call_id,
                runtime=runtime,
            )
    if result is None:
        msg = f"the {country} household calculation returned no result"
        raise RuntimeError(msg)
    return result
