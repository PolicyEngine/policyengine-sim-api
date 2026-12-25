"""Splitting the US local-area dataset by state, and preparing a state from its file.

The dataset is one file whose states are mixed row by row. The precompute
splits it once per data release into one source file per state, and every
state year file is prepared from its own state's file, at deployment and in
workers. These tests use a small source dataset in the certified file's
layout (``fixtures.state_dataset_sources``) and an in-memory bucket.
"""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
import requests
from fixtures import state_dataset_sources as sources
from fixtures.us_prebuilt_inputs import RecordingGcsClient
from google.api_core.exceptions import Forbidden
from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.prebuilt_cache import (
    levels,
    state_sources,
)
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    RunScope,
)
from policyengine_simulation_executor.region_resolution import RegionResolution
from policyengine_simulation_executor.simulation_runtime import DatasetSelection

BUCKET = "bucket-state-sources"
YEAR = 2028
OTHER_ENTRIES = ("_time_period", "_populace_staging_metadata")
# Each state's rows of the sample, by ID and in the order the source stores
# them.
STORED_IDS = {
    "UT": {
        "household": [11, 12, 7],
        "person": [101, 102, 121, 71, 72],
        "tax_unit": [901, 912, 908, 907],
        "spm_unit": [801, 812, 807],
        "family": [701, 707, 712],
        "marital_unit": [601, 602, 607, 608, 612],
    },
    "WY": {
        "household": [5, 3],
        "person": [51, 31],
        "tax_unit": [905, 903],
        "spm_unit": [805, 803],
        "family": [703, 705],
        "marital_unit": [603, 605],
    },
}


@pytest.fixture
def split_inputs(monkeypatch):
    return sources.install_state_sources(monkeypatch, RecordingGcsClient())


def _certified_sha256() -> str:
    """Return the dataset's SHA-256 in the installed .py release."""
    (us_bundle,) = (
        country
        for country in load_installed_bundle().bundle.countries
        if country.country == "us"
    )
    (dataset,) = (
        dataset
        for dataset in us_bundle.datasets
        if dataset.identity == sources.REGIONAL_DATASET
    )
    return dataset.sha256


def _path(state_code: str) -> str:
    return f"state-sources/1/us/{_certified_sha256()}/{state_code}.h5"


def _uploaded_paths(client: RecordingGcsClient) -> list[str]:
    return [path for _bucket, path, _data, _options in client.uploads]


def _state_run(state_code: str, state_fips: int, year: int = YEAR) -> RunScope:
    target = sources.state_year_file_target(state_code, state_fips, year)
    return RunScope(
        country="us",
        year=year,
        region=RegionResolution(
            code=target.subset.region,
            scoping_strategy=target.subset.scoping_strategy,
            state_code=state_code,
        ),
        dataset=DatasetSelection(
            name=sources.REGIONAL_DATASET,
            uri=f"hf://org/repo/{sources.REGIONAL_DATASET}.h5@revision",
            is_default=False,
        ),
    )


@pytest.fixture
def worker_folders(monkeypatch, tmp_path):
    """Give a worker the bucket's name, and keep its temporary folders in the test's."""
    from policyengine_simulation_executor import simulation_runtime

    monkeypatch.setenv("US_STATE_SOURCE_BUCKET", BUCKET)
    monkeypatch.setattr(
        simulation_runtime,
        "_nondefault_data_folder",
        lambda _country, name, _uri: str(tmp_path / "alternate" / name),
    )
    return SimpleNamespace(image=str(tmp_path / "image"))


def test_each_state_file_holds_only_its_states_rows_in_stored_order(
    split_inputs, tmp_path
):
    written = state_sources.split_state_sources(BUCKET)

    assert written == ["UT", "WY"]
    assert _uploaded_paths(split_inputs.client) == [_path("UT"), _path("WY")]
    assert {bucket for bucket, *_upload in split_inputs.client.uploads} == {BUCKET}
    source = sources.write_certified_source(tmp_path / "source.h5")
    for state_code, stored_ids in STORED_IDS.items():
        state_file = tmp_path / f"{state_code}.h5"
        state_file.write_bytes(split_inputs.client.objects[_path(state_code)])
        with (
            pd.HDFStore(source, mode="r") as whole,
            pd.HDFStore(state_file, mode="r") as state,
        ):
            assert sorted(state.keys()) == sorted(whole.keys())
            for entity, ids in stored_ids.items():
                expected = (
                    whole[entity]
                    .set_index(f"{entity}_id", drop=False)
                    .loc[ids]
                    .reset_index(drop=True)
                )
                pd.testing.assert_frame_equal(state[entity], expected, check_exact=True)
            for entry in OTHER_ENTRIES:
                pd.testing.assert_series_equal(state[entry], whole[entry])


def test_a_state_prepared_from_its_file_equals_its_rows_of_the_whole_year_file(
    split_inputs, monkeypatch, tmp_path
):
    """The two routes to a state's year file, both with .py's own create_datasets.

    The whole route is the one the deployment took before the split: .py
    prepares the whole certified dataset, SPM column included, and the
    state's rows are filtered from it.
    """
    from policyengine.provenance.dataset_materialization import (
        DatasetSource,
        MaterializedDataset,
    )
    from policyengine.provenance.manifest import resolve_dataset_reference
    from policyengine.tax_benefit_models.us import datasets as us_datasets
    from policyengine.tax_benefit_models.us.legacy_inputs import (
        RENAMES_RECORD_KEY,
        read_year_file_stamp,
    )
    from policyengine.tax_benefit_models.us.model import US_GROUP_ENTITIES
    from policyengine_simulation_executor.prebuilt_cache.state_datasets import (
        year_file_reuse_problem,
    )

    state_sources.split_state_sources(BUCKET)
    handler = levels.handler_for("us", DatasetLevel.STATE)
    targets = handler.year_file_targets(YEAR)
    for target in targets:
        state_sources.download_state_source(BUCKET, target, tmp_path / "work")
    prepared = handler.write_year_files(YEAR, targets, tmp_path / "work")

    certified_uri = resolve_dataset_reference("us", sources.REGIONAL_DATASET)
    source = sources.write_certified_source(
        tmp_path / "whole" / f"{sources.REGIONAL_DATASET}.h5"
    )
    certified = DatasetSource(
        source_uri=certified_uri,
        path=str(source),
        bundle_dataset=MaterializedDataset(
            data_package_name="populace-us",
            repo_type="dataset",
            revision="revision",
            source_uri=certified_uri,
            sha256=_certified_sha256(),
            path=source,
        ),
    )
    monkeypatch.setattr(
        us_datasets, "materialize_dataset", lambda *_args, **_options: certified
    )
    (whole,) = us_datasets.create_datasets(
        datasets=[sources.REGIONAL_DATASET],
        years=[YEAR],
        data_folder=str(tmp_path / "whole"),
    ).values()

    for target in targets:
        rows = target.subset.scoping_strategy.apply(
            entity_data=whole.data.entity_data,
            group_entities=US_GROUP_ENTITIES,
            year=YEAR,
        )
        filtered = us_datasets.PolicyEngineUSDataset(
            name="filtered",
            description="One state's rows of the whole year file",
            filepath=str(tmp_path / "filtered" / f"{target.subset.code}.h5"),
            year=YEAR,
            metadata=dict(whole.metadata),
            data=us_datasets.USYearData(**rows),
        )
        filtered.save()
        with (
            pd.HDFStore(filtered.filepath, mode="r") as expected,
            pd.HDFStore(prepared[target], mode="r") as actual,
        ):
            for entity in ("person", *US_GROUP_ENTITIES):
                pd.testing.assert_frame_equal(
                    actual[entity], expected[entity], check_exact=True
                )
            statuses = list(actual["spm_unit"]["spm_unit_spm_universe_status"])
        assert statuses == (
            ["INCLUDED", "OUTSIDE", "INCLUDED"]
            if target.subset.code == "UT"
            else ["INCLUDED", "INCLUDED"]
        )
        assert read_year_file_stamp(prepared[target]) == read_year_file_stamp(
            whole.filepath
        )
        (reloaded,) = us_datasets.load_datasets(
            datasets=[sources.REGIONAL_DATASET],
            years=[YEAR],
            data_folder=str(prepared[target].parent),
        ).values()
        assert (
            reloaded.metadata[RENAMES_RECORD_KEY] == whole.metadata[RENAMES_RECORD_KEY]
        )
        assert year_file_reuse_problem(prepared[target], target.dataset) is None


def test_a_household_in_another_states_district_stops_the_split(split_inputs):
    split_inputs.tables = sources.certified_source_tables(wyoming_district_geoid=4903)

    with pytest.raises(RuntimeError, match="congressional district"):
        state_sources.split_state_sources(BUCKET)

    assert split_inputs.client.uploads == []


def test_a_household_without_a_district_code_does_not_stop_the_split(split_inputs):
    split_inputs.tables = sources.certified_source_tables(wyoming_district_geoid=0)

    assert state_sources.split_state_sources(BUCKET) == ["UT", "WY"]


def test_a_state_without_households_stops_the_split(split_inputs):
    split_inputs.states.append(("ID", 16))

    with pytest.raises(ValueError, match="No households in ID"):
        state_sources.split_state_sources(BUCKET)

    assert split_inputs.client.uploads == []


def test_a_household_without_people_is_in_no_state_file(split_inputs, tmp_path):
    # .py leaves it out too when it filters a whole year file to a state.
    household = split_inputs.tables["household"]
    empty = household.iloc[[0]].assign(household_id=99)
    split_inputs.tables["household"] = pd.concat([household, empty], ignore_index=True)

    state_sources.split_state_sources(BUCKET)

    state_file = tmp_path / "UT.h5"
    state_file.write_bytes(split_inputs.client.objects[_path("UT")])
    with pd.HDFStore(state_file, mode="r") as utah:
        assert list(utah["household"]["household_id"]) == STORED_IDS["UT"]["household"]


def test_a_dataset_already_split_is_not_split_again(split_inputs):
    state_sources.split_state_sources(BUCKET)
    stored = dict(split_inputs.client.objects)

    assert state_sources.split_state_sources(BUCKET) == []

    assert split_inputs.downloads == [("us", sources.REGIONAL_DATASET)]
    assert len(split_inputs.client.uploads) == 2
    assert split_inputs.client.objects == stored


def test_a_split_that_stopped_partway_writes_only_the_missing_states(split_inputs):
    # The same table written twice gives other bytes, and the store refuses a
    # second file with other bytes, so a stored state must not be uploaded.
    split_inputs.client.objects[_path("UT")] = b"Utah, from the run that stopped"

    assert state_sources.split_state_sources(BUCKET) == ["WY"]

    assert _uploaded_paths(split_inputs.client) == [_path("WY")]
    assert split_inputs.client.objects[_path("UT")] == (
        b"Utah, from the run that stopped"
    )


def test_a_state_another_split_stored_meanwhile_keeps_its_file(
    split_inputs, monkeypatch
):
    write_state_files = state_sources._write_state_files

    def write_while_another_split_stores_utah(source, state_files):
        write_state_files(source, state_files)
        split_inputs.client.objects[_path("UT")] = b"Utah, from the other split"

    monkeypatch.setattr(
        state_sources, "_write_state_files", write_while_another_split_stores_utah
    )

    assert state_sources.split_state_sources(BUCKET) == ["WY"]

    assert split_inputs.client.objects[_path("UT")] == b"Utah, from the other split"
    assert state_sources.missing_state_sources(BUCKET) == []


def test_a_release_whose_states_use_the_default_dataset_splits_nothing(split_inputs):
    split_inputs.states.clear()

    assert state_sources.split_state_sources(BUCKET) == []
    assert split_inputs.downloads == []


def test_a_missing_state_file_fails_the_run_and_names_the_state(
    split_inputs, worker_folders
):
    with pytest.raises(RuntimeError) as failure:
        levels.run_dataset_folder(
            _state_run("UT", sources.UTAH_FIPS), worker_folders.image
        )

    message = str(failure.value)
    assert "UT" in message
    assert sources.REGIONAL_DATASET in message
    assert _path("UT") in message
    # Nothing falls back to the whole dataset.
    assert split_inputs.downloads == []


def test_an_altered_state_file_fails_the_run_and_names_the_state(
    split_inputs, worker_folders
):
    state_sources.split_state_sources(BUCKET)
    split_inputs.client.objects[_path("UT")] += b"altered"

    with pytest.raises(RuntimeError, match=r"UT.*digest differs"):
        levels.run_dataset_folder(
            _state_run("UT", sources.UTAH_FIPS), worker_folders.image
        )


@pytest.mark.usefixtures("split_inputs")
@pytest.mark.parametrize("error_type", [Forbidden, requests.ConnectionError])
def test_a_storage_error_names_the_state_and_not_the_bucket(
    worker_folders, monkeypatch, error_type
):
    # API v2 stores a failed run's message, which must not name the bucket.
    def refuse(_store, path, _local_path):
        msg = f"GET https://storage.googleapis.com/{BUCKET}/{path}"
        raise error_type(msg)

    monkeypatch.setattr(state_sources.PrebuiltCacheStore, "download_file", refuse)

    with pytest.raises(RuntimeError) as failure:
        levels.run_dataset_folder(
            _state_run("UT", sources.UTAH_FIPS), worker_folders.image
        )

    message = str(failure.value)
    assert f"UT in {sources.REGIONAL_DATASET} at {_path('UT')}" in message
    assert error_type.__name__ in message
    assert BUCKET not in message


@pytest.mark.usefixtures("split_inputs")
def test_a_worker_without_the_buckets_name_fails_and_names_the_variable(
    worker_folders, monkeypatch
):
    monkeypatch.delenv("US_STATE_SOURCE_BUCKET")

    with pytest.raises(RuntimeError, match="US_STATE_SOURCE_BUCKET"):
        levels.run_dataset_folder(
            _state_run("UT", sources.UTAH_FIPS), worker_folders.image
        )


def test_a_worker_prepares_a_state_and_year_once_and_downloads_the_state_once(
    split_inputs, worker_folders, monkeypatch
):
    state_sources.split_state_sources(BUCKET)
    downloaded = []
    prepared = []
    prepare = state_sources.prepare_state_year_file
    download = state_sources.PrebuiltCacheStore.download_file

    def recorded_prepare(source_file, target, year_file):
        prepared.append((target.subset.code, target.year))
        prepare(source_file, target, year_file)

    def recorded_download(store, path, local_path):
        downloaded.append(path)
        return download(store, path, local_path)

    monkeypatch.setattr(state_sources, "prepare_state_year_file", recorded_prepare)
    monkeypatch.setattr(
        state_sources.PrebuiltCacheStore, "download_file", recorded_download
    )

    first, repeated, later_year = (
        levels.run_dataset_folder(
            _state_run("UT", sources.UTAH_FIPS, year), worker_folders.image
        )
        for year in (2030, 2030, 2031)
    )

    assert first == repeated == later_year
    assert first.dataset_source == "on_demand"
    assert prepared == [("UT", 2030), ("UT", 2031)]
    assert downloaded == [_path("UT")]


def test_the_missing_states_are_those_without_a_stored_file(split_inputs):
    split_inputs.client.objects[_path("UT")] = b"Utah"

    assert state_sources.missing_state_sources(BUCKET) == ["WY"]
