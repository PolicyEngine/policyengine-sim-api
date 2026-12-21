"""A part of a UK-wide run is calculated only on data that carries what it needs.

policyengine-uk 3.0.1 gives each household a share of the UK's corporate
sector wealth and of its consumption (``shareholding``, ``consumption_share``,
``carbon_tax``). It divides by the UK totals its dataset carries
(``policyengine_uk.utils.uk_totals``), and, on any household that carries
none, by the weighted total of the households simulated. A part simulates
only its own households, so on data without the totals each part would hand
its households the whole UK's corporate taxes. And a part on the UK-wide
dataset keeps the households of its regions, so a household of no region
would be in no part.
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
CONSTITUENCY_PART = ("constituency/E14001063", "constituency/W07000112")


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
        **{column: [1_000.0, 1_000.0] for column in _uk_total_columns()},
    }
    household.update(columns)
    return pd.DataFrame(household)


def _without_uk_totals() -> pd.DataFrame:
    return _households().drop(columns=_uk_total_columns())


def _dataset(household: pd.DataFrame) -> SimpleNamespace:
    """Return a loaded dataset holding ``household`` as its household table."""
    return SimpleNamespace(data=SimpleNamespace(entity_data={"household": household}))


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
    simulation: PlannedSimulationExecutionInput, household: pd.DataFrame
) -> None:
    from policyengine_simulation_executor.run_execution.uk_part_data import (
        require_uk_part_data,
    )

    require_uk_part_data(simulation, _dataset(household), dataset_name=UK_DATASET)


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
