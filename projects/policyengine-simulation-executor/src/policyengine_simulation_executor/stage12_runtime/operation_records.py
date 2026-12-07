"""Name the database row and Modal call of a v2 Modal function's operation.

Each v2 Modal function opens one telemetry operation. Its attributes reach
the operation's log records and span, but not its metrics, so an operation
that Modal interrupted in production leads straight to the API v1 row it
was working on:

- ``database_table``: the table holding that row, ``household_jobs``,
  ``report_runs`` (a report run, or a household report run),
  ``simulation_runs``, ``cliff_impacts`` or ``household_run_calculations``
  (a household run's extra calculation);
- ``database_row_id``: the row's UUID;
- ``modal_call_id``: the function's own Modal function call ID.

The observability package drops every attribute whose key contains
``household``, among other words, so no key here names one. A call that
works on no detailed-save row (a comparison-path call, a standalone
simulation, a release validation's household calculation) names only its
Modal call. So does a US region-group segment of a cliff calculation: the
segment's record can name only a simulation run, and its cliff result is named
by the simulation worker's operation, which its trace context leads to.

A coordinator's operation also names the report it runs, read from its own
request, under the attribute names API v1's ``run_simulation`` records use:
``country``, ``region``, ``breakdown``, ``scope``, ``simulation_year`` and
``report_type`` (``report_record_attributes``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREAS_BREAKDOWN,
)
from policyengine_simulation_contract.stage12_execution import ReportExecutionInput
from policyengine_simulation_observability.log_records import (
    MODAL_CALL_ID_ATTRIBUTE,
    database_row_attributes,
)
from pydantic import ValidationError

from .local_area_datasets import is_local_area_report

# The tables a v2 Modal function's call works on.
OperationTable = Literal[
    "cliff_impacts",
    "household_jobs",
    "household_run_calculations",
    "report_runs",
    "simulation_runs",
]


def operation_record_attributes(
    table: OperationTable,
    row_id: UUID | None,
    modal_call_id: str | None,
) -> dict[str, str]:
    """Return the operation attributes naming ``row_id`` in ``table`` and the call.

    A missing row or Modal call ID is left out.
    """
    attributes: dict[str, str] = (
        {} if row_id is None else database_row_attributes(table, row_id)
    )
    if modal_call_id:
        attributes[MODAL_CALL_ID_ATTRIBUTE] = modal_call_id
    return attributes


def report_record_attributes(payload: object) -> dict[str, str | int]:
    """Return what a coordinator call's record names about the report it runs.

    Read from the call's own request, under API v1's ``run_simulation``
    attribute names and values: the country, the region code (``us``,
    ``state/ca``), the scope (``macro`` for a dataset's population,
    ``household`` for one household), the simulation year, the report type
    (``single_year``, or ``budget_window_year`` for one year of a budget
    window) and, for a UK report on the local-area dataset, the
    ``local_areas`` breakdown. A request that can't be read names none of
    them: the coordinator refuses it itself, and telemetry never fails a
    call.
    """
    try:
        report = ReportExecutionInput.model_validate(payload)
    except ValidationError:
        return {}
    simulation = report.baseline
    attributes: dict[str, str | int] = {
        "country": simulation.geography.country,
        "region": simulation.geography.region,
        "scope": "macro" if simulation.population.kind == "dataset" else "household",
        "simulation_year": simulation.year,
        "report_type": report.report_type,
    }
    if _is_local_area_report(report):
        attributes["breakdown"] = LOCAL_AREAS_BREAKDOWN
    return attributes


def _is_local_area_report(report: ReportExecutionInput) -> bool:
    """Whether ``report`` is on the local-area dataset; False if unreadable."""
    try:
        return is_local_area_report(report)
    except Exception:  # noqa: BLE001  # telemetry never fails a call; aggregation decides it again
        return False


def row_id_or_none(value: object) -> UUID | None:
    """Return ``value`` as a UUID, or None when it is missing or not a UUID.

    Telemetry names only a well-formed ID; the function refuses a malformed
    one itself.
    """
    if value is None:
        return None
    try:
        return UUID(str(value))
    except ValueError:
        return None


def report_run_named_by(context: object) -> UUID | None:
    """Return the report run a coordinator call's context names, if any."""
    if not isinstance(context, Mapping):
        return None
    report_run = context.get("report_run")
    if not isinstance(report_run, Mapping):
        return None
    return row_id_or_none(report_run.get("report_run_id"))


def simulation_run_named_by(context: object) -> UUID | None:
    """Return the simulation run a simulation worker call's context names, if any."""
    if not isinstance(context, Mapping):
        return None
    return row_id_or_none(context.get("simulation_run_id"))


def cliff_result_named_by(context: object) -> UUID | None:
    """Return the cliff result a simulation worker call's context names, if any."""
    if not isinstance(context, Mapping):
        return None
    return row_id_or_none(context.get("cliff_result_id"))


def simulation_worker_record_attributes(
    context: object, modal_call_id: str | None
) -> dict[str, str]:
    """Return the operation attributes of a simulation worker's call.

    The call works on the cliff result its context names, or else on the
    simulation run it names.
    """
    cliff_result_id = cliff_result_named_by(context)
    if cliff_result_id is not None:
        return operation_record_attributes(
            "cliff_impacts", cliff_result_id, modal_call_id
        )
    return operation_record_attributes(
        "simulation_runs", simulation_run_named_by(context), modal_call_id
    )
