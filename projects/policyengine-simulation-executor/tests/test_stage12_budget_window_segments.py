"""A budget window's later years are split into US region groups as one year is.

Every year after a budget window's first has an input derived from another
year's (``year_calculation``), whether the simulation service starts it
among the first years or another year's coordinator starts it
(``ModalYearStarter``, used here). The started year's coordinator gives each
simulation the plan every run of that simulation stores
(``resolve_simulation_output_plan``), and the US simulation worker splits a
simulation into the 20 region groups when ``should_segment_simulation`` says
so: a US national simulation not marked ``segmented: false``, whether or not
its own policy turns a labour-supply response on. These tests take a started
year's two simulations from the year starter's call and pass them through the
same planner, with the installed US model, and the same split rule.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from policyengine_simulation_contract.stage12_execution import (
    ReportExecutionInput,
    ReportRunIds,
    SimulationRole,
)
from policyengine_simulation_executor.stage12_runtime import budget_window_scheduling
from policyengine_simulation_executor.stage12_runtime.budget_window_scheduling import (
    ModalYearStarter,
)
from policyengine_simulation_executor.stage12_runtime.output_planning import (
    plan_simulation_input,
    resolve_simulation_output_plan,
)
from policyengine_simulation_executor.stage12_runtime.partition import (
    should_segment_simulation,
)
from policyengine_stage12_persistence import YearToStart
from stage12_fake_report_runs import report_run_context, report_run_input

if TYPE_CHECKING:
    from policyengine_simulation_contract.stage12_execution import (
        PlannedSimulationExecutionInput,
    )

LATER_YEAR = 2027
LATER_YEAR_RUNS = ReportRunIds(
    report_run_id=UUID("00000000-0000-0000-0000-0000000003a1"),
    baseline_simulation_run_id=UUID("00000000-0000-0000-0000-0000000003b1"),
    reform_simulation_run_id=UUID("00000000-0000-0000-0000-0000000003c1"),
)
# Reforms in the form the simulation service gives a coordinator: each
# parameter's value over a dated period, an open-ended value's ending in 2200.
WHOLE_WINDOW_PERIOD = "2026-01-01.2200-12-31"
CHILD_TAX_CREDIT_REFORM = {
    "gov.irs.credits.ctc.amount.base[0].amount": {WHOLE_WINDOW_PERIOD: 3_000},
}
LABOUR_SUPPLY_RESPONSE_REFORM = {
    "gov.simulation.labor_supply_responses.elasticities.income": {
        WHOLE_WINDOW_PERIOD: 0.1
    },
}


def _first_year(
    reform_policy: dict[str, Any], *, options: dict[str, Any]
) -> ReportExecutionInput:
    """Return a US national window's first year, both sides given ``options``."""
    first_year = report_run_input()
    return first_year.model_copy(
        update={
            "baseline": first_year.baseline.model_copy(update={"options": options}),
            "reform": first_year.reform.model_copy(
                update={"policy": reform_policy, "options": options}
            ),
        }
    )


def _later_year_simulations(
    monkeypatch, first_year: ReportExecutionInput
) -> dict[SimulationRole, PlannedSimulationExecutionInput]:
    """Start the later year as a coordinator does; plan its two simulations.

    The year starter's Modal call is replaced by one that records the
    started coordinator's input.
    """
    started_inputs: list[dict[str, Any]] = []

    def function_from_name(*_args, **_kwargs):
        def spawn(year_input, _year_context, **_spawn_options):
            started_inputs.append(year_input)
            return SimpleNamespace(object_id="fc-later-year")

        return SimpleNamespace(spawn=spawn)

    fake_modal = SimpleNamespace(Function=SimpleNamespace(from_name=function_from_name))
    monkeypatch.setattr(
        budget_window_scheduling, "import_module", lambda _module_name: fake_modal
    )
    starter = ModalYearStarter(
        payload=first_year.model_dump(mode="json"),
        context=report_run_context().model_dump(mode="json"),
    )

    starter(YearToStart(year=LATER_YEAR, run_ids=LATER_YEAR_RUNS))

    (started_input,) = started_inputs
    later_year = ReportExecutionInput.model_validate(started_input)
    return {
        side.role: plan_simulation_input(side, resolve_simulation_output_plan(side))
        for side in (later_year.baseline, later_year.reform)
    }


def _split_by_role(
    simulations: dict[SimulationRole, PlannedSimulationExecutionInput],
) -> dict[SimulationRole, bool]:
    return {
        role: should_segment_simulation(simulation)
        for role, simulation in simulations.items()
    }


def test_both_simulations_of_a_later_us_national_year_run_in_segments(
    monkeypatch,
) -> None:
    simulations = _later_year_simulations(
        monkeypatch, _first_year(CHILD_TAX_CREDIT_REFORM, options={})
    )

    for simulation in simulations.values():
        assert simulation.year == LATER_YEAR
        assert (simulation.geography.country, simulation.geography.region) == (
            "us",
            "us",
        )
        assert simulation.output_plan.requirements.include_cliff_impacts is False
    assert _split_by_role(simulations) == {
        SimulationRole.BASELINE: True,
        SimulationRole.REFORM: True,
    }


def test_a_labour_supply_response_reform_is_split_as_its_baseline_is(
    monkeypatch,
) -> None:
    simulations = _later_year_simulations(
        monkeypatch, _first_year(LABOUR_SUPPLY_RESPONSE_REFORM, options={})
    )

    # Each simulation is planned on its own policy, so only the reform's
    # plan turns the response on.
    assert {
        role: simulation.output_plan.requirements.labor_supply_response_active
        for role, simulation in simulations.items()
    } == {SimulationRole.BASELINE: False, SimulationRole.REFORM: True}
    assert _split_by_role(simulations) == {
        SimulationRole.BASELINE: True,
        SimulationRole.REFORM: True,
    }


def test_a_window_marked_unsegmented_keeps_the_mark_in_its_later_years(
    monkeypatch,
) -> None:
    # No API v2 request sends this option; a window given it is built here.
    simulations = _later_year_simulations(
        monkeypatch,
        _first_year(CHILD_TAX_CREDIT_REFORM, options={"segmented": False}),
    )

    assert {role: simulation.options for role, simulation in simulations.items()} == {
        SimulationRole.BASELINE: {"segmented": False},
        SimulationRole.REFORM: {"segmented": False},
    }
    assert _split_by_role(simulations) == {
        SimulationRole.BASELINE: False,
        SimulationRole.REFORM: False,
    }
