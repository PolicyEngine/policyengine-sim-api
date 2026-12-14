"""The request and answer of a household report run's extra calculations.

``POST /reports/{report_id}/runs/{report_run_id}/household-calculations``
calculates other variables of each side's simulation run, or its household
across axes, under the run's household, policy, dynamic, year and
versions. The answer names each side's extra calculation, found or created,
and its status; the household function records the calculated household on
it.
"""

from __future__ import annotations

from uuid import UUID

from policyengine_simulation_contract.household_execution import Axes
from policyengine_simulation_persistence import SimulationStatus
from pydantic import BaseModel, ConfigDict

from policyengine_simulation_entry.economy_api_models import ReportVariables
from policyengine_simulation_entry.requested_versions import VersionedRequest


class HouseholdRunCalculationRequest(VersionedRequest):
    """The variables to calculate on each side's run, and any axes to vary.

    ``variables`` names at least one variable, each once and none with a NUL
    character. ``axes`` varies
    inputs across points as a household calculation's axes do; without it,
    the household is calculated as stored. Identical requests, whatever
    their order of variables, share one calculation per run that hasn't
    failed. The versions it names must be the report run's own.
    """

    variables: ReportVariables
    axes: Axes = None


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class HouseholdRunCalculationState(_Answer):
    """One side's extra calculation, the simulation run it is of, and its status."""

    household_run_calculation_id: UUID
    simulation_run_id: UUID
    status: SimulationStatus


class HouseholdRunCalculationsCreated(_Answer):
    """Each side's extra calculation of the report run.

    ``reform`` is null for a report of the baseline alone. Sides naming one
    simulation run name one calculation.
    """

    report_id: UUID
    report_run_id: UUID
    baseline: HouseholdRunCalculationState
    reform: HouseholdRunCalculationState | None
