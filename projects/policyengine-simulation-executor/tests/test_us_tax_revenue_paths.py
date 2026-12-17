"""The US tax figure counts federal employer payroll tax on every path that builds it.

Three paths build a US report's budget: API v2's aggregate over the two
retained output files (``stage12_runtime.aggregation.build_aggregate_report``),
the older segmented nationwide merge of the region groups' microdata
(``segmented_national_reduce.build_national_output``) and an older single run
(``simulation_runtime._run_simulation_impl_core``). Each is given the same
frames, and each patches only its output builder, to one that builds just the
budget with the real ``_build_budgetary_impact``, so each path's own stand-in
or simulation objects reach the figure.

Under the reform each household's ``household_tax`` rises by 100, and its one
person's employer Social Security, Medicare and federal unemployment taxes by
30, 7 and 1. Households and people are weighted 1 and 2, so the tax figure is
138 x 3.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from fixtures.spm_doubles import installed_spm_selection, spm_capable_simulation
from fixtures.weighted_frames import weighted_entity_frame
from policyengine_simulation_executor import segmented_national_reduce
from policyengine_simulation_executor import (
    simulation_output_builder as simulation_output_builder_module,
)
from policyengine_simulation_executor.segmented_national_reduce import (
    NationalReduceInputs,
    build_national_output,
)
from policyengine_simulation_executor.simulation_output_builder import (
    SimulationOutputBuilder,
)
from policyengine_simulation_executor.simulation_runtime import (
    RegionResolution,
    _country_module,
    _run_simulation_impl_core,
)
from policyengine_simulation_executor.stage12_runtime import (
    RetainedSimulationOutput,
    build_aggregate_report,
)
from stage12_fake_stores import FakeArtifacts
from stage12_runtime_support import report_execution_input
from test_simulation_output_fakes import TrackingRuntime

WEIGHTS = (1.0, 2.0)
EXPECTED_TAX_REVENUE_IMPACT = (100.0 + 30.0 + 7.0 + 1.0) * sum(WEIGHTS)
# Each household's benefits rise by 10.
EXPECTED_BUDGETARY_IMPACT = EXPECTED_TAX_REVENUE_IMPACT - 10.0 * sum(WEIGHTS)
# The US entities without a figure of their own, which a US dataset holds.
OTHER_US_ENTITIES = ("marital_unit", "family", "spm_unit", "tax_unit")


def _household_columns(side: str) -> dict[str, list[float]]:
    """Return the two households' columns under the baseline or the reform."""
    reform = side == "reform"
    return {
        "household_id": [1, 2],
        "household_weight": list(WEIGHTS),
        "household_net_income": [100.0, 200.0],
        "household_tax": [120.0, 140.0] if reform else [20.0, 40.0],
        "household_benefits": [15.0, 20.0] if reform else [5.0, 10.0],
        "household_state_income_tax": [2.0, 3.0],
    }


def _person_columns(side: str) -> dict[str, list[float]]:
    """Return the two people's columns, one in each household."""
    reform = side == "reform"
    return {
        "person_id": [1, 2],
        "person_household_id": [1, 2],
        "person_weight": list(WEIGHTS),
        "employer_social_security_tax": [80.0, 90.0] if reform else [50.0, 60.0],
        "employer_medicare_tax": [17.0, 19.0] if reform else [10.0, 12.0],
        "employer_federal_unemployment_tax": [5.0, 5.0] if reform else [4.0, 4.0],
    }


def _entity_columns(side: str) -> dict[str, dict[str, list[float]]]:
    """Return every US entity's columns under the baseline or the reform."""
    return {
        "household": _household_columns(side),
        "person": _person_columns(side),
        **{
            entity: {f"{entity}_id": [1, 2], f"{entity}_weight": list(WEIGHTS)}
            for entity in OTHER_US_ENTITIES
        },
    }


class BudgetOnlyBuilder(SimulationOutputBuilder):
    """The real output builder, building only the budget it is given frames for."""

    def serialize(self) -> dict[str, object]:
        """Return the budget alone, as the real builder computes it."""
        return {"budget": self._build_budgetary_impact().model_dump(mode="json")}


def _assert_the_figures_count_employer_tax(budget: dict[str, float]) -> None:
    assert budget["tax_revenue_impact"] == pytest.approx(EXPECTED_TAX_REVENUE_IMPACT)
    assert budget["budgetary_impact"] == pytest.approx(EXPECTED_BUDGETARY_IMPACT)


def test_api_v2s_aggregate_counts_federal_employer_payroll_tax(monkeypatch) -> None:
    monkeypatch.setattr(
        simulation_output_builder_module, "SimulationOutputBuilder", BudgetOnlyBuilder
    )
    report = report_execution_input()
    # The fixture's reform policy names no parameter; the budget needs none.
    report = report.model_copy(
        update={"reform": report.reform.model_copy(update={"policy": {}})}
    )
    artifacts = FakeArtifacts()

    def retained(side: str, simulation) -> RetainedSimulationOutput:
        frames = {
            entity: pd.DataFrame(columns)
            for entity, columns in _entity_columns(side).items()
        }
        return RetainedSimulationOutput(frames, artifacts.add_simulation(simulation))

    aggregate = build_aggregate_report(
        report=report,
        baseline=retained("baseline", report.baseline),
        reform=retained("reform", report.reform),
    )

    _assert_the_figures_count_employer_tax(aggregate["result"]["budget"])


def _region_group_output(row: int) -> dict[str, object]:
    """Return one region group's output, holding household ``row`` and its person."""
    payload: dict[str, dict] = {"dtypes": {}}
    for side in ("baseline", "reform"):
        tables = {
            entity: {name: [values[row]] for name, values in columns.items()}
            for entity, columns in _entity_columns(side).items()
        }
        payload[side] = tables
        payload["dtypes"][side] = {
            entity: {
                name: str(pd.Series(values).dtype) for name, values in table.items()
            }
            for entity, table in tables.items()
        }
    return {"_microdata": payload}


def test_the_older_segmented_merge_counts_federal_employer_payroll_tax(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        segmented_national_reduce, "SimulationOutputBuilder", BudgetOnlyBuilder
    )

    output = build_national_output(
        [_region_group_output(0), _region_group_output(1)],
        NationalReduceInputs(
            country="us",
            simulation_params={"country": "us", "scope": "macro"},
            country_module=_country_module("us"),
            year=2026,
        ),
    )

    _assert_the_figures_count_employer_tax(output["budget"])


def test_an_older_single_run_counts_federal_employer_payroll_tax(monkeypatch) -> None:
    selection = installed_spm_selection()

    def simulation(side: str) -> SimpleNamespace:
        columns = _entity_columns(side)
        frames = SimpleNamespace(
            household=weighted_entity_frame(columns["household"]),
            person=weighted_entity_frame(columns["person"], entity="person"),
        )
        return spm_capable_simulation(
            selection, output_dataset=SimpleNamespace(data=frames)
        )

    simulations = [simulation("baseline"), simulation("reform")]
    built = iter(simulations)
    runtime_module = "policyengine_simulation_executor.simulation_runtime"
    monkeypatch.setattr(
        f"{runtime_module}._country_module",
        lambda _country: SimpleNamespace(model=SimpleNamespace(version="1.0.0")),
    )
    monkeypatch.setattr(
        f"{runtime_module}.resolve_region",
        lambda **_kwargs: RegionResolution(code="us", dataset_reference=None),
    )
    monkeypatch.setattr(
        f"{runtime_module}._load_dataset",
        lambda _params, country_module, selection, data_folder=None: object(),
    )
    monkeypatch.setattr(
        f"{runtime_module}._build_simulation", lambda _params, **_kwargs: next(built)
    )
    monkeypatch.setattr(f"{runtime_module}.SimulationOutputBuilder", BudgetOnlyBuilder)

    output = _run_simulation_impl_core(
        {
            "country": "us",
            "baseline": {},
            "reform": {"gov.test.parameter": {"2026-01-01.2100-12-31": 2}},
        },
        runtime=TrackingRuntime(),
    )

    _assert_the_figures_count_employer_tax(output["budget"])
