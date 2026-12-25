"""Small US year files for the per-state dataset tests.

The files are written with policyengine.py's own ``PolicyEngineUSDataset.save()``
and year-file stamp, with the stamp's record of the source dataset and package
versions that ``create_datasets`` writes, and carry the SPM record the
installed release expects for the regional dataset, so .py's reuse checks
treat them as it would a year file ``create_datasets`` wrote. Three
households: two in Utah (state FIPS 49) and one in Wyoming (56), with uneven
weights on every entity.

``write_certified_source`` writes the other kind of file: a small source
dataset in the layout of the certified one, before .py has prepared any year.
``install_state_sources`` makes it the dataset that the split into one source
file per state downloads.
"""

from __future__ import annotations

import importlib
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
from policyengine.core.scoping_strategy import RowFilterStrategy
from policyengine_simulation_executor import simulation_runtime
from policyengine_simulation_executor.prebuilt_cache import levels_us, store
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    SubsetFilter,
    YearFileTarget,
    prebuilt_folder,
)

from fixtures.weighted_frames import weighted_entity_frame

if TYPE_CHECKING:
    import pytest
    from microdf import MicroDataFrame

REGIONAL_DATASET = "populace_us_2024_acs_local"
UTAH_FIPS = 49
WYOMING_FIPS = 56


def source_entity_frames(
    *, wyoming_district_geoid: int = 5600
) -> dict[str, MicroDataFrame]:
    """Return the six US entity frames of the three-household sample."""
    return {
        "household": weighted_entity_frame(
            {
                "household_id": [1, 2, 3],
                "household_weight": [10.0, 20.0, 30.0],
                "state_fips": [UTAH_FIPS, UTAH_FIPS, WYOMING_FIPS],
                "congressional_district_geoid": [4901, 4902, wyoming_district_geoid],
            }
        ),
        "person": weighted_entity_frame(
            {
                "person_id": [1, 2, 3, 4],
                "person_household_id": [1, 1, 2, 3],
                "person_tax_unit_id": [1, 1, 2, 3],
                "person_spm_unit_id": [1, 1, 2, 3],
                "person_family_id": [1, 1, 2, 3],
                "person_marital_unit_id": [1, 2, 3, 4],
                "person_weight": [10.0, 11.0, 20.0, 30.0],
                "age": [40, 12, 70, 33],
            },
            entity="person",
        ),
        "tax_unit": weighted_entity_frame(
            {"tax_unit_id": [1, 2, 3], "tax_unit_weight": [10.0, 20.0, 30.0]},
            entity="tax_unit",
        ),
        "spm_unit": weighted_entity_frame(
            {
                "spm_unit_id": [1, 2, 3],
                "spm_unit_weight": [10.0, 20.0, 30.0],
                "spm_unit_spm_universe_status": ["INCLUDED"] * 3,
            },
            entity="spm_unit",
        ),
        "family": weighted_entity_frame(
            {"family_id": [1, 2, 3], "family_weight": [10.0, 20.0, 30.0]},
            entity="family",
        ),
        "marital_unit": weighted_entity_frame(
            {
                "marital_unit_id": [1, 2, 3, 4],
                "marital_unit_weight": [10.0, 11.0, 20.0, 30.0],
            },
            entity="marital_unit",
        ),
    }


def certified_source_tables(
    *, wyoming_district_geoid: int = 5600
) -> dict[str, pd.DataFrame]:
    """Return the six stored tables of a small source dataset.

    Five households, with Utah's and Wyoming's rows mixed and IDs out of
    order, as in the certified file. Only households carry a weight. The
    records are of the three kinds .py derives an SPM scope for: ACS housing
    units, ACS group quarters (household 12) and ASEC records (household 7),
    which have no ACS record type.
    """
    acs, asec = "acs_2024_1yr", "asec"
    household = pd.DataFrame(
        {
            "household_id": [11, 5, 12, 7, 3],
            "state_fips": [
                UTAH_FIPS,
                WYOMING_FIPS,
                UTAH_FIPS,
                UTAH_FIPS,
                WYOMING_FIPS,
            ],
            "congressional_district_geoid": [
                4901,
                5600,
                4902,
                4901,
                wyoming_district_geoid,
            ],
            "household_support_channel": [acs, acs, acs, asec, acs],
            "TYPEHUGQ": [1.0, 1.0, 3.0, np.nan, 1.0],
            "net_worth": [250_000.0, 1_000.5, 0.0, -300.25, 42.0],
            "household_weight": [10.0, 20.0, 30.0, 40.0, 50.0],
        }
    )
    person = pd.DataFrame(
        {
            "person_id": [101, 102, 51, 121, 71, 72, 31],
            "person_household_id": [11, 11, 5, 12, 7, 7, 3],
            "person_tax_unit_id": [901, 901, 905, 912, 907, 908, 903],
            "person_spm_unit_id": [801, 801, 805, 812, 807, 807, 803],
            "person_family_id": [701, 701, 705, 712, 707, 707, 703],
            "person_marital_unit_id": [601, 602, 605, 612, 607, 608, 603],
            "person_support_channel": [acs, acs, acs, acs, asec, asec, acs],
            "RELSHIPP": [20.0, 25.0, 20.0, 38.0, np.nan, np.nan, 20.0],
            "age": [40.0, 12.0, 70.0, 19.0, 33.0, 35.0, 58.0],
            "is_female": [True, False, True, False, False, True, True],
            "employment_income_before_lsr": [
                52_000.0,
                0.0,
                0.0,
                4_000.75,
                31_000.0,
                18_500.0,
                77_000.0,
            ],
            "social_security_retirement": [0.0, 0.0, 21_000.0, 0.0, 0.0, 0.0, 0.0],
        }
    )
    return {
        "household": household,
        "person": person,
        "tax_unit": pd.DataFrame(
            {
                "tax_unit_id": [905, 901, 912, 908, 907, 903],
                "takes_up_eitc": [True, False, True, False, True, True],
                "health_savings_account_ald": [0.0, 1_500.0, 0.0, 0.0, 25.5, 0.0],
            }
        ),
        "spm_unit": pd.DataFrame(
            {
                "spm_unit_id": [801, 805, 812, 803, 807],
                "takes_up_snap_if_eligible": [True, False, True, True, False],
                "spm_unit_energy_subsidy": [0.0, 300.0, 0.0, 12.5, 0.0],
            }
        ),
        "family": pd.DataFrame(
            {
                "family_id": [701, 703, 705, 707, 712],
                "family_support_channel": [acs, acs, acs, asec, acs],
            }
        ),
        "marital_unit": pd.DataFrame(
            {"marital_unit_id": [601, 602, 603, 605, 607, 608, 612]}
        ),
    }


def write_certified_source(
    path: Path, tables: dict[str, pd.DataFrame] | None = None
) -> Path:
    """Write a source dataset at ``path`` in the certified file's own layout.

    That is a pandas HDFStore of the six tables in fixed format, with the
    data year and the producer's metadata beside them as one-row series.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with (
        warnings.catch_warnings(),
        pd.HDFStore(path, mode="w") as store,
    ):
        warnings.simplefilter("ignore", pd.errors.PerformanceWarning)
        for entity, table in (tables or certified_source_tables()).items():
            store.put(entity, table)
        store.put("_time_period", pd.Series([2024]), format="table")
        store.put(
            "_populace_staging_metadata",
            pd.Series(['{"build": "sample"}']),
            format="table",
        )
    return path


def state_year_file_target(
    state_code: str, state_fips: int, year: int
) -> YearFileTarget:
    """Return the state handler's year file target for one state of the dataset."""
    return YearFileTarget(
        country="us",
        level=DatasetLevel.STATE,
        dataset=REGIONAL_DATASET,
        year=year,
        subset=SubsetFilter(
            region=f"state/{state_code.lower()}",
            code=state_code,
            variable="state_fips",
            value=state_fips,
            scoping_strategy=RowFilterStrategy(
                variable_name="state_fips", variable_value=state_fips
            ),
        ),
        folder=prebuilt_folder("us", REGIONAL_DATASET, state_code),
    )


def install_state_sources(monkeypatch: pytest.MonkeyPatch, client: Any) -> Any:  # noqa: ANN401  # any stand-in for google.cloud.storage.Client, and a namespace of the inputs
    """Make the small source dataset the one the split into states reads.

    The state handler gives targets for ``states`` (Utah and Wyoming), the US
    model registers ``district_geoids``, .py's download of the certified
    dataset writes ``tables`` and records the call in ``downloads``, and every
    ``PrebuiltCacheStore`` opened without a client uses ``client``. A test may
    change each value on the returned namespace before it splits.
    """
    # .py's US modules bind the download function when they are first imported.
    # Imported here, they keep .py's own, which reads each state's local file.
    importlib.import_module("policyengine.tax_benefit_models.us.datasets")
    from policyengine.provenance import dataset_materialization

    inputs = SimpleNamespace(
        client=client,
        states=[("UT", UTAH_FIPS), ("WY", WYOMING_FIPS)],
        district_geoids=[4901, 4902, 4903, 4904, 5600],
        tables=certified_source_tables(),
        downloads=[],
    )

    def materialize_dataset(
        country: str, dataset: str, *, data_dir: Path
    ) -> SimpleNamespace:
        inputs.downloads.append((country, dataset))
        path = write_certified_source(
            Path(data_dir) / f"{dataset}.h5", tables=inputs.tables
        )
        return SimpleNamespace(path=str(path))

    def regions_of_type(region_type: str) -> list[SimpleNamespace]:
        if region_type != "congressional_district":
            return []
        return [
            SimpleNamespace(
                scoping_strategy=RowFilterStrategy(
                    variable_name="congressional_district_geoid", variable_value=geoid
                )
            )
            for geoid in inputs.district_geoids
        ]

    country_module = SimpleNamespace(
        model=SimpleNamespace(
            region_registry=SimpleNamespace(get_by_type=regions_of_type)
        )
    )
    monkeypatch.setattr(
        levels_us.UsStateHandler,
        "year_file_targets",
        lambda _handler, year: [
            state_year_file_target(state_code, state_fips, year)
            for state_code, state_fips in inputs.states
        ],
    )
    monkeypatch.setattr(
        simulation_runtime, "_country_module", lambda _country: country_module
    )
    monkeypatch.setattr(
        dataset_materialization, "materialize_dataset", materialize_dataset
    )
    monkeypatch.setattr(store, "_default_client", lambda: client)
    return inputs


def year_file_metadata(dataset: str = REGIONAL_DATASET) -> dict:
    """Return the metadata a ``create_datasets`` year file of ``dataset`` carries."""
    from policyengine.tax_benefit_models.us.datasets import (
        _expected_legacy_spm_profile,
    )
    from policyengine.tax_benefit_models.us.legacy_inputs import RENAMES_RECORD_KEY
    from policyengine.tax_benefit_models.us.legacy_spm.record import (
        RECORD_KEY,
        LegacySPMRecord,
    )

    metadata: dict = {RENAMES_RECORD_KEY: {}}
    profile = _expected_legacy_spm_profile(dataset)
    if profile is not None:
        metadata[RECORD_KEY] = LegacySPMRecord(
            profile=profile, outside_spm_units=0, included_spm_units=3
        ).model_dump(mode="json")
    return metadata


def write_year_file(
    folder: Path,
    *,
    year: int,
    dataset: str = REGIONAL_DATASET,
    entity_frames: dict[str, MicroDataFrame] | None = None,
    stamp: bool = True,
) -> Path:
    """Write ``<folder>/<dataset>_year_<year>.h5`` as ``create_datasets`` would.

    With ``stamp``, the year-file stamp records the source and package
    versions .py expects for ``dataset`` read from ``folder``.
    """
    from policyengine.tax_benefit_models.us.datasets import (
        PolicyEngineUSDataset,
        USYearData,
        _year_file_request,
    )
    from policyengine.tax_benefit_models.us.legacy_inputs import (
        write_year_file_stamp,
        year_file_stamp,
    )

    path = folder / f"{dataset}_year_{year}.h5"
    PolicyEngineUSDataset(
        name=f"{dataset}-year-{year}",
        description=f"Test year file for {year}",
        filepath=str(path),
        year=year,
        metadata=year_file_metadata(dataset),
        data=USYearData(**(entity_frames or source_entity_frames())),
    ).save()
    if stamp:
        stamp_record = year_file_stamp()
        _stem, stamp_record["identity"] = _year_file_request(
            dataset, str(folder), allow_local=False
        )
        write_year_file_stamp(path, stamp_record)
    return path


def stored_ids(path: Path, entity: str) -> list[int]:
    """Return an entity's ids as stored in a year file, in row order."""
    with pd.HDFStore(path, mode="r") as store:
        return [int(value) for value in store[entity][f"{entity}_id"]]


def stored_weights(path: Path, entity: str) -> list[float]:
    """Return an entity's stored weights, in row order."""
    with pd.HDFStore(path, mode="r") as store:
        return [float(value) for value in store[entity][f"{entity}_weight"]]
