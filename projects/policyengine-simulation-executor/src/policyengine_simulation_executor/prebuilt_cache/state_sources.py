"""One source file per state of the US state-level dataset, and year files from them.

State and district runs read the US state-level dataset (ACS-local). It is
one certified file whose states are mixed row by row, so reading one state
means reading all of it, which takes more memory than a worker reserves. The
precompute splits that file once per data release (``split_state_sources``)
into one file per state, kept beside the prebuilt files at

    state-sources/<split version>/us/<dataset SHA-256>/<STATE>.h5

Every state year file is prepared from its own state's file
(``download_state_source``, then ``prepare_state_year_file``): by the
precompute for the years it builds, and by a worker for any other year.
Nothing falls back to the whole dataset: a missing or altered state file
fails the run. No manifest names these files, so whatever deletes old objects
from a bucket must keep the files of every dataset a deployed release uses.

A state's year file prepared this way equals the state's rows of the whole
dataset's year file, because .py prepares each row from that row, from rows
of the same state and from national parameters. The one difference is the
legacy SPM record's count of units, which is the state's own.
"""

from __future__ import annotations

import gc
import os
import tempfile
import warnings
from pathlib import Path
from typing import TYPE_CHECKING, cast

import pandas as pd
from google.api_core.exceptions import NotFound

from policyengine_simulation_executor.installed_bundle import load_installed_bundle

from . import levels
from .state_datasets import year_file_reuse_problem
from .store import OtherDataStoredError, PrebuiltCacheStore

if TYPE_CHECKING:
    from collections.abc import Mapping
    from types import ModuleType

    from policyengine.tax_benefit_models.us.datasets import PolicyEngineUSDataset

    from .levels import SubsetFilter, YearFileTarget

US = "us"
# The version of the split itself. Raise it when a change here would write
# other rows or tables, so the new files don't meet the old ones' paths.
STATE_SOURCE_SCHEMA = 1
# The bucket a worker downloads its state's file from. The worker images set
# it, each to the bucket its own precompute fills.
STATE_SOURCE_BUCKET_ENV = "US_STATE_SOURCE_BUCKET"


def state_source_path(dataset_sha256: str, state_code: str) -> str:
    """Return the bucket path of one state's rows of a dataset.

    It names no .py version: a later release with the same dataset reads the
    same files.
    """
    return f"state-sources/{STATE_SOURCE_SCHEMA}/{US}/{dataset_sha256}/{state_code}.h5"


def resolve_state_source_bucket() -> str:
    """Return the bucket ``US_STATE_SOURCE_BUCKET`` names, or raise ``RuntimeError``."""
    bucket = os.environ.get(STATE_SOURCE_BUCKET_ENV)
    if not bucket:
        msg = f"State source bucket is not configured; set {STATE_SOURCE_BUCKET_ENV}"
        raise RuntimeError(msg)
    return bucket


def _subset(target: YearFileTarget) -> SubsetFilter:
    if target.subset is None:
        msg = f"Not one state's rows: {target}"
        raise ValueError(msg)
    return target.subset


def _certified_path(target: YearFileTarget) -> str:
    """Return the bucket path of ``target``'s state in the installed bundle."""
    dataset_sha256 = next(
        (
            dataset.sha256
            for country in load_installed_bundle().bundle.countries
            if country.country == US
            for dataset in country.datasets
            if dataset.identity == target.dataset
        ),
        None,
    )
    if dataset_sha256 is None:
        msg = f"Dataset {target.dataset!r} is not in the installed {US} bundle"
        raise ValueError(msg)
    return state_source_path(dataset_sha256, _subset(target).code)


def _states_without_a_file(store: PrebuiltCacheStore) -> list[YearFileTarget]:
    """Return a target for each state whose source file the bucket lacks.

    The states are those the state handler builds year files for: none when
    the bundle sends states to the default dataset. They are the same for
    every year, so the first prebuilt year stands for all.
    """
    prebuilt = levels.prebuilt_for(US)
    if prebuilt is None:
        return []
    handler = prebuilt.handlers[levels.DatasetLevel.STATE]
    return [
        target
        for target in handler.year_file_targets(prebuilt.years[0])
        if not store.exists(_certified_path(target))
    ]


def missing_state_sources(bucket: str) -> list[str]:
    """Return the code of each state whose source file ``bucket`` lacks."""
    return [
        _subset(target).code
        for target in _states_without_a_file(PrebuiltCacheStore(bucket))
    ]


def split_state_sources(bucket: str) -> list[str]:
    """Store each state's rows of the state-level dataset; return the states written.

    Returns at once when the bucket has every state's file. Otherwise .py
    downloads the certified dataset and checks its SHA-256, and only the
    states without a file are written. Writing the same table twice gives
    other bytes, and the store keeps the first file, so a state that another
    split of the dataset stores in the meantime keeps that split's file.
    Raises ``RuntimeError``, before writing anything, for a dataset in which a
    household sits in another state's district.
    """
    from policyengine.provenance.dataset_materialization import materialize_dataset

    store = PrebuiltCacheStore(bucket)
    targets = _states_without_a_file(store)
    if not targets:
        return []
    datasets = {target.dataset for target in targets}
    if len(datasets) > 1:
        msg = f"States load more than one dataset: {sorted(datasets)}"
        raise ValueError(msg)
    (dataset,) = datasets
    with tempfile.TemporaryDirectory(prefix="policyengine-state-sources-") as folder:
        source = materialize_dataset(US, dataset, data_dir=Path(folder))
        state_files = {
            target: Path(folder) / "states" / f"{_subset(target).code}.h5"
            for target in targets
        }
        _write_state_files(Path(source.path), state_files)
        written = []
        for target, state_file in state_files.items():
            try:
                uploaded, _stored = store.upload_file(
                    _certified_path(target), state_file
                )
            except OtherDataStoredError:
                uploaded = False
            if uploaded:
                written.append(_subset(target).code)
    return written


def _write_state_files(
    source: Path, state_files: Mapping[YearFileTarget, Path]
) -> None:
    """Write each state's rows of every table of ``source``, one table at a time.

    A state's rows are the people in its households, those households and the
    other units those people belong to, in the order ``source`` stores them.
    That is what .py keeps when it filters a prepared year file to a state, so
    a household without people is in neither. The columns, their types and the
    file's other entries stay as they are.
    """
    import h5py
    from policyengine.tax_benefit_models.us.model import US_GROUP_ENTITIES

    from policyengine_simulation_executor.simulation_runtime import (  # noqa: PLC0415  # resolved per call so tests can patch simulation_runtime._country_module
        _country_module,
    )

    other_units = [entity for entity in US_GROUP_ENTITIES if entity != "household"]
    people_units: dict[YearFileTarget, dict[str, pd.Series]] = {}
    with pd.HDFStore(source, mode="r") as whole:
        household = _stored_table(whole, "household")
        _require_districts_within_their_states(
            household, _registered_district_geoids(_country_module(US))
        )
        households = {
            target: _households_of(household, target) for target in state_files
        }
        del household

        person = _stored_table(whole, "person")
        for target, state_file in state_files.items():
            rows = households.pop(target)
            people = _rows_with(
                person, "person_household_id", _column(rows, "household_id")
            )
            _put_table(state_file, "person", people)
            occupied = _rows_with(
                rows, "household_id", _column(people, "person_household_id")
            )
            _put_table(state_file, "household", occupied)
            # Copied, or each column would keep the block of people columns it
            # is stored in.
            people_units[target] = {
                entity: _column(people, f"person_{entity}_id").copy()
                for entity in other_units
            }
        del person

        for entity in other_units:
            units = _stored_table(whole, entity)
            for target, state_file in state_files.items():
                in_state = _rows_with(
                    units, f"{entity}_id", people_units[target][entity]
                )
                _put_table(state_file, entity, in_state)

    tables = {"person", *US_GROUP_ENTITIES}
    with h5py.File(source, "r") as whole_file:
        other_entries = [name for name in whole_file if name not in tables]
        for state_file in state_files.values():
            with h5py.File(state_file, "a") as file:
                for name in other_entries:
                    whole_file.copy(name, file)


def _stored_table(store: pd.HDFStore, entity: str) -> pd.DataFrame:
    return cast("pd.DataFrame", store[entity])


def _column(table: pd.DataFrame, name: str) -> pd.Series:
    return cast("pd.Series", table[name])


def _rows_with(
    table: pd.DataFrame, column: str, values: pd.Series | list[int]
) -> pd.DataFrame:
    """Return the rows whose ``column`` holds one of ``values``, in stored order."""
    return cast("pd.DataFrame", table[_column(table, column).isin(values)])


def _households_of(household: pd.DataFrame, target: YearFileTarget) -> pd.DataFrame:
    """Return the household rows of ``target``'s state; ``ValueError`` when none."""
    subset = _subset(target)
    rows = _rows_with(household, subset.variable, [subset.value])
    if rows.empty:
        msg = f"No households in {subset.code} in {target.dataset}"
        raise ValueError(msg)
    return rows


def _put_table(state_file: Path, entity: str, rows: pd.DataFrame) -> None:
    """Add one table to a state's file, in the layout the certified file has."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    with warnings.catch_warnings():
        # Text columns are pickled, as the certified file's are.
        warnings.simplefilter("ignore", pd.errors.PerformanceWarning)
        with pd.HDFStore(state_file, mode="a") as store:
            store.put(entity, rows.reset_index(drop=True))


def _registered_district_geoids(country_module: ModuleType) -> set[int]:
    """Return the district codes the US congressional-district regions filter on."""
    return {
        int(region.scoping_strategy.variable_value)
        for region in country_module.model.region_registry.get_by_type(
            "congressional_district"
        )
    }


def _require_districts_within_their_states(
    household: pd.DataFrame, district_geoids: set[int]
) -> None:
    """Refuse a dataset in which a household sits in another state's district.

    District requests read their state's file and filter it by
    ``congressional_district_geoid`` (state FIPS times 100 plus the district
    number). A household whose code names a district of another state would
    be missing from that district's results, so the split stops instead. A
    code that names no district, such as an unassigned 0, matches no district
    request on either path and changes no result. Both columns are labels;
    nothing here is weighted.
    """
    if "congressional_district_geoid" not in household.columns:
        return
    district = _column(household, "congressional_district_geoid")
    in_another_state = district.isin(sorted(district_geoids)) & (
        (district // 100) != _column(household, "state_fips")
    )
    if in_another_state.any():
        msg = (
            "Some households have a congressional district code that names "
            "another state's district; their state's file would not match "
            "that district's results"
        )
        raise RuntimeError(msg)


def downloaded_state_source(target: YearFileTarget, work_folder: Path) -> Path:
    """Return where ``download_state_source`` puts ``target``'s state in a work folder.

    A folder per state, and the certified dataset's own file name, which .py
    names the year files after.
    """
    filename = f"{levels.dataset_stem(target)}.h5"
    return Path(work_folder) / "source" / _subset(target).code / filename


def download_state_source(
    bucket: str, target: YearFileTarget, work_folder: Path
) -> Path:
    """Download ``target``'s state's source file into ``work_folder``; return it.

    A file already there is kept: it was moved into place only after its
    SHA-256 matched the one stored with it. Raises ``RuntimeError``, naming
    the state, the dataset and the path, when the bucket has no such file, its
    bytes don't match or it can't be read. A storage error's own message names
    the bucket, and API v2 stores a failed run's message, so only the error's
    class is repeated.
    """
    state_file = downloaded_state_source(target, work_folder)
    if state_file.is_file():
        return state_file
    path = _certified_path(target)
    source_file = f"source file of {_subset(target).code} in {target.dataset} at {path}"
    try:
        PrebuiltCacheStore(bucket).download_file(path, state_file)
    except (FileNotFoundError, NotFound) as error:
        msg = f"There is no {source_file}; a deployment's precompute writes it"
        raise RuntimeError(msg) from error
    except RuntimeError as error:
        msg = f"Could not use the {source_file}: {error}"
        raise RuntimeError(msg) from error
    except Exception as error:
        msg = f"Could not read the {source_file} ({type(error).__name__})"
        raise RuntimeError(msg) from error
    return state_file


def prepare_state_year_file(
    source_file: Path, target: YearFileTarget, year_file: Path
) -> None:
    """Prepare one state's ``year_file`` from the state's own source file.

    .py's ``create_datasets`` prepares it, as it does a whole dataset. The
    result is then given what .py gives only a file it knows as certified:
    the legacy SPM column and record, and a stamp naming the certified
    dataset, without which .py would prepare the file again. The file is
    moved into place only once .py's reuse checks accept it; ``RuntimeError``
    if they don't, or if ``source_file`` hasn't been downloaded.
    """
    from policyengine.tax_benefit_models.us.datasets import (
        _year_file_request,
        create_datasets,
    )
    from policyengine.tax_benefit_models.us.legacy_inputs import (
        write_year_file_stamp,
        year_file_stamp,
    )

    if not source_file.is_file():
        msg = (
            f"No source file of {_subset(target).code} in {target.dataset} at "
            f"{source_file}; download it first"
        )
        raise RuntimeError(msg)
    year_file.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=year_file.parent) as folder:
        (prepared,) = create_datasets(
            datasets=[str(source_file)],
            years=[target.year],
            data_folder=folder,
            allow_unmanaged=True,
        ).values()
        # Preparing the file runs a Microsimulation, whose objects hold
        # reference cycles; release them before the state's tables are read
        # again.
        gc.collect()
        _stem, identity = _year_file_request(target.dataset, folder, allow_local=False)
        _add_spm_declarations(
            prepared,
            source_file,
            certified_sha256=identity["source"]["sha256"],
            data_folder=Path(folder),
        )
        temporary = Path(folder) / year_file.name
        prepared.model_copy(update={"filepath": str(temporary)}).save()
        # save() writes the file without a stamp, so stamp it afterwards, as
        # create_datasets does.
        write_year_file_stamp(temporary, {**year_file_stamp(), "identity": identity})
        problem = year_file_reuse_problem(temporary, target.dataset)
        if problem is not None:
            msg = f"ensure_datasets would not reuse {year_file}: {problem}"
            raise RuntimeError(msg)
        temporary.replace(year_file)


def _add_spm_declarations(
    prepared: PolicyEngineUSDataset,
    source_file: Path,
    *,
    certified_sha256: str | None,
    data_folder: Path,
) -> None:
    """Add the legacy SPM column and record that .py gives the certified dataset.

    .py derives them, from the stored tables, only for a file whose SHA-256
    its registry lists. A state's file has another SHA-256, so the certified
    dataset's is looked up here and .py's own functions do the rest. A
    dataset the registry doesn't list needs neither. One that the registry
    gives an independence list can't be prepared by state: .py refuses a list
    that names people the tables don't hold. The certified dataset has none.
    """
    from policyengine.tax_benefit_models.us.legacy_spm import (
        RECORD_KEY,
        add_to_year_file_frames,
        derive_declarations,
        legacy_spm_source,
    )

    spm_source = legacy_spm_source(certified_sha256)
    if spm_source is None:
        return
    with pd.HDFStore(source_file, mode="r") as stored:
        declarations = derive_declarations(
            spm_source,
            _stored_table(stored, "person"),
            _stored_table(stored, "household"),
            data_dir=data_folder,
        )
    tables = prepared.data
    if tables is None:  # create_datasets always returns the tables it wrote
        msg = f"create_datasets returned no tables for {source_file}"
        raise RuntimeError(msg)
    add_to_year_file_frames(tables.person, tables.spm_unit, declarations)
    prepared.metadata[RECORD_KEY] = declarations.record.model_dump(mode="json")
