"""The precomputed US baselines are planned as a simulation run stores its output.

A report run's coordinator plans each simulation run with the plan its
simulation alone decides (``resolve_simulation_output_plan``), and a worker
looks a current-law baseline up in the precomputed cache under that plan's
digest. The precompute must plan its baselines the same way, or no report
run's US national baseline finds its precomputed file.
"""

from __future__ import annotations

import pandas as pd
import pytest
from fake_report_runs import BASELINE_RUN_ID, FakeReportRuns, simulation_run_context
from fake_stores import FakeArtifacts
from policyengine_simulation_contract.run_contracts import (
    SimulationExecutionInput,
    compute_output_plan_sha256,
)
from policyengine_simulation_executor.prebuilt_cache import precompute_planning
from policyengine_simulation_executor.run_execution import (
    SimulationCalculation,
    SimulationWorkerDependencies,
    run_single_simulation,
)
from policyengine_simulation_executor.run_execution.output_planning import (
    labor_supply_response_columns,
    resolve_simulation_output_plan,
)
from policyengine_simulation_executor.run_execution.partition import US_REGION_GROUPS
from policyengine_simulation_executor.run_files import deserialize_simulation_frames

PERIOD = "2026-01-01.2100-12-31"
LABOR_SUPPLY_SETTINGS = {
    "gov.simulation.labor_supply_responses.elasticities.income": {PERIOD: -0.05},
    "gov.simulation.labor_supply_responses.elasticities.substitution.all": {
        PERIOD: 0.25
    },
}


def _planned_frames(output_plan) -> dict[str, pd.DataFrame]:
    """Return one row of ones in every column ``output_plan`` names."""
    return {
        entity.entity: pd.DataFrame(
            {column: [1.0] for column in entity.materialized_variables}
        ).assign(**{f"{entity.entity}_id": [1]})
        for entity in output_plan.entities
    }


@pytest.mark.parametrize("reform", [False, True])
def test_a_precomputed_simulation_is_planned_as_its_simulation_run_stores_it(
    reform: bool,  # noqa: FBT001  # the parametrized side
) -> None:
    first_year = precompute_planning.country_prebuilt("us").years[0]
    planned = precompute_planning.scoped_planned_simulation(
        first_year, US_REGION_GROUPS[0], reform=reform
    )
    unplanned = SimulationExecutionInput.model_validate(
        planned.model_dump(mode="json", exclude={"output_plan"})
    )

    stored_plan = resolve_simulation_output_plan(unplanned)

    assert compute_output_plan_sha256(planned.output_plan) == (
        compute_output_plan_sha256(stored_plan)
    )


def test_a_labour_supply_only_baseline_reads_the_precomputed_baselines() -> None:
    first_year = precompute_planning.country_prebuilt("us").years[0]
    precomputed = precompute_planning.scoped_planned_simulation(
        first_year, US_REGION_GROUPS[0]
    )
    baseline = SimulationExecutionInput.model_validate(
        {
            **precomputed.model_dump(mode="json", exclude={"output_plan"}),
            "simulation_execution_id": str(BASELINE_RUN_ID),
            "policy": LABOR_SUPPLY_SETTINGS,
            "options": {},
        }
    )
    context = simulation_run_context().model_copy(
        update={
            "worker_version": baseline.bundle.policyengine_version,
            "bundle_manifest_sha256": baseline.bundle.bundle_manifest_sha256,
            "artifact_prefix": f"run-inputs/staging/{baseline.evaluation_id}",
        }
    )
    calculated = []
    artifacts = FakeArtifacts()

    def segmented_calculator(simulation, _cancellation_requested):
        calculated.append(simulation)
        return SimulationCalculation(frames=_planned_frames(simulation.output_plan))

    run_single_simulation(
        baseline.model_dump(mode="json"),
        context.model_dump(mode="json"),
        required_country="us",
        modal_call_id="fc-baseline-worker",
        dependencies=SimulationWorkerDependencies(
            artifacts=artifacts,
            report_runs=FakeReportRuns(),
            segmented_calculator=segmented_calculator,
        ),
    )

    # Its first group of states is the precomputed baseline, but for the run's ID.
    (simulation,) = calculated
    assert (
        simulation.model_copy(
            update={
                "options": precomputed.options,
                "simulation_execution_id": precomputed.simulation_execution_id,
            }
        )
        == precomputed
    )
    # The run's file holds the responses its own plan names, all zero.
    (payload,) = artifacts.payloads.values()
    person = deserialize_simulation_frames(payload)["person"]
    for column in labor_supply_response_columns("us")["person"]:
        assert person[column].tolist() == [0.0]
    assert person["weekly_hours_worked"].tolist() == [1.0]
