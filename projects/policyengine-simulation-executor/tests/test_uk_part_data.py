"""A part of a UK-wide run is calculated only on data that carries what it needs.

policyengine-uk 3.0.1 gives each household a share of the UK's corporate
sector wealth and of its consumption (``shareholding``, ``consumption_share``,
``carbon_tax``). It divides by the UK totals its dataset carries
(``policyengine_uk.utils.uk_totals``), and, on any household that carries
none, by the weighted total of the households simulated. A part simulates
only its own households, so on data without the totals each part would hand
its households the whole UK's corporate taxes. A part keeps the households
of its regions or constituencies, so a household of no region, or of a
constituency .py does not register, would be in no part. The report ranks
the merged households in ascending ``household_id``, so the data must list
them in that order. And ``attends_private_school`` and
``months_since_last_birthday`` are calculated over every household unless the
data stores them.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pandas as pd
import pytest
from policyengine_simulation_contract.run_contracts import (
    PlannedSimulationExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor.run_execution.output_planning import (
    segment_part_output_plan,
)
from run_execution_support import bundle_provenance, planned_simulation

UK_DATASET = "populace_uk_2024"
UK_DATASET_URI = f"hf://policyengine/populace-uk/{UK_DATASET}.h5@revision"
REGION_PART = ("region/NORTH_EAST", "region/WALES")
CONSTITUENCIES = ("E14001063", "W07000112")
CONSTITUENCY_PART = tuple(f"constituency/{code}" for code in CONSTITUENCIES)
STORED_PERSON_COLUMNS = ("attends_private_school", "months_since_last_birthday")


def _uk_total_columns(key: str | None = None) -> list[str]:
    """Return the columns carrying the UK totals: of ``key``, or of both keys."""
    from policyengine_uk.utils.uk_totals import (
        KEYS,
        components,
        total_name,
        uk_total_columns,
    )

    if key is None:
        return uk_total_columns()
    assert key in KEYS
    return [total_name(component) for component in components(key)]


def _households(**columns: list) -> pd.DataFrame:
    """Return two households, in North East England and Wales, with every UK total."""
    household = {
        "household_id": [1, 2],
        "household_weight": [1.0, 1.0],
        "region": ["NORTH_EAST", "WALES"],
        "constituency_code_oa": list(CONSTITUENCIES),
        **{column: [1_000.0, 1_000.0] for column in _uk_total_columns()},
    }
    household.update(columns)
    return pd.DataFrame(household)


def _without_uk_totals() -> pd.DataFrame:
    return _households().drop(columns=_uk_total_columns())


def _people(*, without: str | None = None) -> pd.DataFrame:
    """Return one person in each household, with the columns a part needs stored."""
    person = {
        "person_id": [1, 2],
        "person_household_id": [1, 2],
        "attends_private_school": [False, False],
        "months_since_last_birthday": [3.0, 9.0],
    }
    if without is not None:
        del person[without]
    return pd.DataFrame(person)


def _dataset(
    household: pd.DataFrame, person: pd.DataFrame | None = None
) -> SimpleNamespace:
    """Return a loaded dataset holding ``household`` and ``person`` tables."""
    return SimpleNamespace(
        data=SimpleNamespace(
            entity_data={
                "household": household,
                "person": _people() if person is None else person,
            }
        )
    )


def _uk_country_module(constituencies: tuple[str, ...] = CONSTITUENCIES):
    """Return a UK country module whose model registers ``constituencies``."""

    def get_by_type(region_type: str) -> list[SimpleNamespace]:
        if region_type != "constituency":
            return []
        return [
            SimpleNamespace(code=f"constituency/{code}", region_type="constituency")
            for code in constituencies
        ]

    return SimpleNamespace(
        model=SimpleNamespace(region_registry=SimpleNamespace(get_by_type=get_by_type))
    )


def _uk_simulation(
    region_group: tuple[str, ...] | None = None, *, planned_as_a_part: bool = True
) -> PlannedSimulationExecutionInput:
    """Return a UK-wide simulation, or one of ``region_group``.

    With a region group it is a part of a split UK-wide run, which stores the
    part columns (``segment_part_output_plan``), unless ``planned_as_a_part``
    is False: then it is a group of regions requested as it is, such as a
    group of nations.
    """
    payload = planned_simulation(SimulationRole.BASELINE).model_dump(mode="json")
    provenance = bundle_provenance()
    payload["geography"] = {"country": "uk", "region": "uk"}
    payload["bundle"] = provenance.model_copy(
        update={
            "country_package_name": "policyengine-uk",
            "country_package_version": "3.0.1",
            "dataset": provenance.dataset.model_copy(
                update={"identity": UK_DATASET, "uri": UK_DATASET_URI}
            ),
        }
    ).model_dump(mode="json")
    payload["population"]["artifact"]["uri"] = UK_DATASET_URI
    payload["output_plan"]["country"] = "uk"
    simulation = PlannedSimulationExecutionInput.model_validate(payload)
    if region_group is None:
        return simulation
    update: dict = {
        "options": {**simulation.options, "region_group": list(region_group)}
    }
    if planned_as_a_part:
        update["output_plan"] = segment_part_output_plan(simulation.output_plan)
    return simulation.model_copy(update=update)


def _require_uk_part_data(
    simulation: PlannedSimulationExecutionInput,
    household: pd.DataFrame,
    *,
    person: pd.DataFrame | None = None,
    country_module: object | None = None,
) -> None:
    from policyengine_simulation_executor.run_execution.uk_part_data import (
        require_uk_part_data,
    )

    require_uk_part_data(
        simulation,
        _dataset(household, person),
        dataset_name=UK_DATASET,
        country_module=_uk_country_module()
        if country_module is None
        else country_module,
    )


@pytest.mark.parametrize("part", [REGION_PART, CONSTITUENCY_PART])
def test_a_uk_part_is_calculated_on_data_with_every_uk_total(part) -> None:
    _require_uk_part_data(_uk_simulation(part), _households())


@pytest.mark.parametrize("key", ["corporate_sector_wealth", "consumption"])
def test_a_uk_part_refuses_data_without_a_uk_total(key: str) -> None:
    household = _households().drop(columns=_uk_total_columns(key))

    with pytest.raises(
        ValueError, match=rf"'{UK_DATASET}' carries no UK total of {key} for 2 "
    ):
        _require_uk_part_data(_uk_simulation(REGION_PART), household)


def test_a_uk_part_refuses_data_with_a_household_whose_total_is_zero() -> None:
    # The model divides by the simulated households' own total on each
    # household whose carried total is 0, so one such household is enough.
    zeroed = {column: [1_000.0, 0.0] for column in _uk_total_columns("consumption")}

    with pytest.raises(ValueError, match=r"no UK total of consumption for 1 "):
        _require_uk_part_data(_uk_simulation(CONSTITUENCY_PART), _households(**zeroed))


def test_a_uk_region_part_refuses_a_household_in_no_region() -> None:
    household = _households(region=["NORTH_EAST", "UNKNOWN"])

    with pytest.raises(ValueError, match=r"1 household .*\('UNKNOWN'\)"):
        _require_uk_part_data(_uk_simulation(REGION_PART), household)


def test_a_constituency_part_reads_no_region() -> None:
    # Its households are those of its constituencies, whatever their region.
    household = _households(region=["NORTH_EAST", "UNKNOWN"])

    _require_uk_part_data(_uk_simulation(CONSTITUENCY_PART), household)


@pytest.mark.parametrize(
    "simulation",
    [
        pytest.param(_uk_simulation(), id="UK-wide"),
        pytest.param(
            _uk_simulation(
                ("country/england", "country/wales"), planned_as_a_part=False
            ),
            id="group-of-nations",
        ),
        pytest.param(
            planned_simulation(SimulationRole.BASELINE).model_copy(
                update={"options": {"region_group": ["state/ca", "state/or"]}}
            ),
            id="US-part",
        ),
    ],
)
def test_only_a_uk_part_needs_the_uk_totals(simulation) -> None:
    # A whole run sums its own households, which are all of them, and a
    # group of regions requested as it is keeps the model's own behaviour.
    household = _without_uk_totals().assign(region=["NORTH_EAST", "UNKNOWN"])

    _require_uk_part_data(simulation, household)


@pytest.mark.parametrize("part", [REGION_PART, CONSTITUENCY_PART])
def test_a_uk_part_refuses_households_out_of_id_order(part) -> None:
    # The report calculates the merged tenths in ascending household_id, as
    # the model ranks a whole run's households in the order the data lists.
    household = _households().iloc[::-1].reset_index(drop=True)

    with pytest.raises(ValueError, match="ascending household_id"):
        _require_uk_part_data(_uk_simulation(part), household)


@pytest.mark.parametrize("column", STORED_PERSON_COLUMNS)
def test_a_uk_part_refuses_data_without_a_stored_person_column(column: str) -> None:
    with pytest.raises(ValueError, match=rf"no {column} column"):
        _require_uk_part_data(
            _uk_simulation(REGION_PART), _households(), person=_people(without=column)
        )


def test_a_constituency_part_refuses_a_household_in_no_registered_constituency() -> (
    None
):
    # A constituency .py does not register is in no part, and nor are its
    # households.
    country_module = _uk_country_module(constituencies=CONSTITUENCIES[:1])

    with pytest.raises(ValueError, match=r"1 household .*\('W07000112'\)"):
        _require_uk_part_data(
            _uk_simulation(CONSTITUENCY_PART),
            _households(),
            country_module=country_module,
        )


def test_a_part_whose_plan_already_stores_a_part_column_is_checked() -> None:
    # Were total_wealth one of the UK plan's own columns, a part's plan would
    # hold it as the plan does, and the part is still checked.
    simulation = _uk_simulation()
    plan = simulation.output_plan
    entities = [
        entity_plan.model_copy(
            update={
                "materialized_variables": tuple(
                    sorted({*entity_plan.materialized_variables, "total_wealth"})
                )
            }
        )
        if entity_plan.entity == "household"
        else entity_plan
        for entity_plan in plan.entities
    ]
    whole_plan = type(plan).model_validate(
        plan.model_copy(update={"entities": tuple(entities)}).model_dump()
    )
    part = simulation.model_copy(
        update={
            "options": {**simulation.options, "region_group": list(REGION_PART)},
            "output_plan": segment_part_output_plan(whole_plan),
        }
    )

    with pytest.raises(ValueError, match="no UK total of corporate_sector_wealth"):
        _require_uk_part_data(part, _without_uk_totals())


def test_a_uk_part_on_data_without_uk_totals_fails_before_simulating(
    monkeypatch,
) -> None:
    from policyengine_simulation_executor import simulation_runtime
    from policyengine_simulation_executor.prebuilt_cache import levels
    from policyengine_simulation_executor.run_execution import (
        local_area_datasets,
    )
    from policyengine_simulation_executor.run_execution import simulation as worker
    from policyengine_simulation_executor.simulation_runtime import (
        DatasetSelection,
        RegionResolution,
    )

    selection = DatasetSelection(name=UK_DATASET, uri=UK_DATASET_URI, is_default=True)
    monkeypatch.setattr(worker, "_require_installed_bundle", lambda _: None)
    monkeypatch.setattr(local_area_datasets, "uk_area_regions_routed", lambda: False)
    monkeypatch.setattr(simulation_runtime, "setup_gcp_credentials", nullcontext)
    monkeypatch.setattr(
        simulation_runtime, "_country_module", lambda _country: object()
    )
    monkeypatch.setattr(
        simulation_runtime, "resolve_region", lambda **_: RegionResolution(code="uk")
    )
    monkeypatch.setattr(
        simulation_runtime,
        "_resolve_dataset_selection",
        lambda _params, *, region_resolution: selection,
    )
    monkeypatch.setattr(levels, "prebuilt_dataset_folder", lambda *_args: None)
    monkeypatch.setattr(
        simulation_runtime,
        "_load_dataset",
        lambda _params, *, selection, country_module, data_folder=None: _dataset(
            _without_uk_totals()
        ),
    )
    monkeypatch.setattr(
        worker,
        "build_cached_simulation",
        lambda *_args, **_kwargs: pytest.fail("simulated a part without UK totals"),
    )

    with pytest.raises(ValueError, match="no UK total of corporate_sector_wealth"):
        worker.calculate_simulation_frames(_uk_simulation(REGION_PART))
