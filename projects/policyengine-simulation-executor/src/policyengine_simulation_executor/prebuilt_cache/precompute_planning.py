"""Plan the prebuilt cache through the level handlers: targets, identities and work.

The level handlers (``levels``) say which year files and baselines a country
builds for each year and where the image keeps them; ``cache_levels`` says
which of those levels this cache covers. This module turns each target into
the cache's own file identity and records whether the bucket holds it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import NAMESPACE_URL, uuid5

from policyengine_simulation_contract.installed_bundle import SUPPORTED_COUNTRIES
from policyengine_simulation_contract.run_contracts import (
    BundleProvenance,
    DatasetArtifactMediaType,
    DatasetArtifactReference,
    DatasetPopulationInput,
    DatasetProvenance,
    GeographySelection,
    PlannedSimulationExecutionInput,
    SimulationExecutionInput,
    SimulationRole,
    compute_output_plan_sha256,
)

from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.run_execution.cached_simulation import (
    qualifying_cache_identity,
)
from policyengine_simulation_executor.run_execution.local_area_datasets import (
    run_dataset_selection,
)
from policyengine_simulation_executor.run_execution.output_planning import (
    plan_simulation_input,
    resolve_simulation_output_plan,
    segment_part_output_plan,
)
from policyengine_simulation_executor.run_execution.partition import US_REGION_GROUPS
from policyengine_simulation_executor.run_execution.worker_inputs import (
    simulation_runtime_params,
)
from policyengine_simulation_executor.simulation_runtime import (
    _country_module,
    resolve_region,
)

from .cache_levels import (
    WHOLE_DATASET_LEVELS,
    cache_baseline_levels,
    cache_year_file_levels,
)
from .keys import (
    BaselineCacheIdentity,
    DatasetCacheIdentity,
    StateDatasetCacheIdentity,
    canonical_digest,
    collect_dataset_identity,
    collect_state_dataset_identity,
)
from .levels import (
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    YearFileTarget,
    prebuilt_for,
    year_file_name,
)
from .models import (
    BaselinePlanEntry,
    CacheBundleIdentity,
    DatasetPlanEntry,
    PrecomputePlan,
    StateDatasetPlanEntry,
    WorkSelection,
)
from .store import PrebuiltCacheStore

if TYPE_CHECKING:
    from collections.abc import Sequence

    from policyengine_simulation_contract.installed_bundle import (
        CountryId,
        ResolvedBundle,
    )

DETERMINISM_SCHEMA = "repeat-check-1"


def required_baseline_levels(country: str) -> tuple[DatasetLevel, ...]:
    """Return the cache's baseline levels for ``country``; ``RuntimeError`` if none.

    The precompute's determinism check, the manifest's publication and the
    deployed worker's check each probe a precomputed baseline, so a cache
    without one is refused before anything is built.
    """
    baseline_levels = cache_baseline_levels(country)
    if not baseline_levels:
        msg = (
            f"The {country} v2 cache needs at least one baseline level: its "
            "precompute, manifest and deploy check each probe a baseline"
        )
        raise RuntimeError(msg)
    return baseline_levels


def bundle_country(country: str) -> CountryId:
    """Return ``country`` as an installed bundle country; ``ValueError`` otherwise."""
    if country not in SUPPORTED_COUNTRIES:
        msg = f"{country!r} is not an installed bundle country"
        raise ValueError(msg)
    return cast("CountryId", country)


def country_prebuilt(country: str) -> CountryPrebuilt:
    """Return ``country``'s handler settings; ``RuntimeError`` for a country without."""
    prebuilt = prebuilt_for(country)
    if prebuilt is None:
        msg = f"No prebuilt-file handlers exist for {country}"
        raise RuntimeError(msg)
    return prebuilt


# The plan entry level each whole-dataset level's baselines are listed under.
WHOLE_DATASET_ENTRY_LEVELS: dict[DatasetLevel, Literal["national", "local_area"]] = {
    DatasetLevel.NATIONAL: "national",
    DatasetLevel.LOCAL_AREA: "local_area",
}


def whole_year_file_targets(country: str, year: int) -> list[YearFileTarget]:
    """Return the whole-dataset year files the cache builds for ``year``, by level.

    Every cache year-file level but the state level, whose files are subsets
    and need the country model to list. Each target's folder names its
    dataset, so no two share a folder.
    """
    prebuilt = country_prebuilt(country)
    return [
        target
        for level in cache_year_file_levels(country)
        if level is not DatasetLevel.STATE
        for target in prebuilt.handlers[level].year_file_targets(year)
        if target.subset is None
    ]


def whole_year_file_target(country: str, year: int, folder: str) -> YearFileTarget:
    """Return the whole-dataset year file the cache builds in ``folder`` for ``year``.

    Raises ``RuntimeError`` when the handlers plan none there.
    """
    targets = [
        target
        for target in whole_year_file_targets(country, year)
        if target.folder == folder
    ]
    if len(targets) != 1:
        msg = f"The {country} handlers plan no {year} year file in {folder}"
        raise RuntimeError(msg)
    return targets[0]


def whole_year_file_identity(target: YearFileTarget) -> DatasetCacheIdentity:
    """Return the cache identity of a whole-dataset year file target."""
    return collect_dataset_identity(
        load_installed_bundle(),
        country=bundle_country(target.country),
        year=target.year,
        dataset=target.dataset,
    )


def level_year_file(country: str, level: DatasetLevel, year: int) -> YearFileTarget:
    """Return the one whole-dataset year file ``level``'s handler plans for ``year``."""
    targets = [
        target
        for target in country_prebuilt(country).handlers[level].year_file_targets(year)
        if target.subset is None
    ]
    if len(targets) != 1:
        msg = (
            f"The {country} {level} handler plans {len(targets)} whole year files "
            f"for {year}, not one"
        )
        raise RuntimeError(msg)
    return targets[0]


def _bundle_identity(country: CountryId) -> CacheBundleIdentity:
    resolved = load_installed_bundle()
    country_bundle = next(
        item for item in resolved.bundle.countries if item.country == country
    )
    return CacheBundleIdentity(
        bundle_manifest_sha256=resolved.bundle_manifest_sha256,
        policyengine_version=resolved.bundle.policyengine_version,
        core_package_version=resolved.bundle.core_package_version,
        country_package_version=country_bundle.country_package_version,
        data_package_version=country_bundle.data_package_version,
        data_artifact_revision=country_bundle.data_artifact_revision,
        default_dataset=country_bundle.default_dataset,
    )


def _planned_pair(
    year: int,
    country: CountryId = "us",
    region: str | None = None,
    *,
    dataset_name: str | None = None,
) -> tuple[PlannedSimulationExecutionInput, PlannedSimulationExecutionInput]:
    """Return the planned baseline and reform of a cache request.

    ``region`` None plans the whole country on its default dataset, which a
    region group then scopes. A region plans that region as the entry
    service sends it: on the dataset the bundle names for the region's type,
    or the default dataset when it names none. ``dataset_name`` names the
    bundle dataset instead, as the entry service names the UK's dense dataset for a
    local-area report; its provenance and population then name that dataset.
    """
    resolved = load_installed_bundle()
    country_bundle = next(
        item for item in resolved.bundle.countries if item.country == country
    )
    dataset_identity = country_bundle.default_dataset
    if region is not None:
        dataset_identity = (
            country_bundle.dataset_for_region(region) or country_bundle.default_dataset
        )
    if dataset_name is not None:
        dataset_identity = dataset_name
    dataset = next(
        (item for item in country_bundle.datasets if item.identity == dataset_identity),
        None,
    )
    if dataset is None:
        msg = f"Dataset {dataset_identity!r} is not in the installed {country} bundle"
        raise RuntimeError(msg)
    provenance = BundleProvenance(
        policyengine_version=resolved.bundle.policyengine_version,
        country_package_name=country_bundle.country_package_name,
        country_package_version=country_bundle.country_package_version,
        dataset=DatasetProvenance(
            identity=dataset.identity,
            uri=dataset.uri,
            artifact_revision=dataset.artifact_revision,
            data_package_name=country_bundle.data_package_name,
            data_package_version=country_bundle.data_package_version,
        ),
        bundle_manifest_sha256=resolved.bundle_manifest_sha256,
    )
    population = DatasetPopulationInput(
        artifact=DatasetArtifactReference(
            uri=dataset.uri,
            media_type=DatasetArtifactMediaType.HDF5,
            content_sha256=dataset.sha256,
        )
    )
    evaluation_name = (
        f"prebuilt-cache:{year}"
        if region is None
        else f"prebuilt-cache:{year}:{region}"
    )
    if dataset_name is not None:
        evaluation_name = f"{evaluation_name}:{dataset_name}"
    evaluation_id = uuid5(NAMESPACE_URL, evaluation_name)

    def simulation(role: SimulationRole) -> SimulationExecutionInput:
        return SimulationExecutionInput(
            evaluation_id=evaluation_id,
            simulation_execution_id=uuid5(evaluation_id, role.value),
            role=role,
            policy={},
            population=population,
            year=year,
            geography=GeographySelection(
                country=country, region=country if region is None else region
            ),
            bundle=provenance,
        )

    # Each side is planned as its simulation run stores its output, the plan
    # a report run's worker looks its current-law baseline up under.
    baseline, reform = (
        simulation(SimulationRole.BASELINE),
        simulation(SimulationRole.REFORM),
    )
    return (
        plan_simulation_input(baseline, resolve_simulation_output_plan(baseline)),
        plan_simulation_input(reform, resolve_simulation_output_plan(reform)),
    )


def scoped_planned_simulation(
    year: int,
    group: tuple[str, ...],
    *,
    reform: bool = False,
    country: CountryId = "us",
    dataset_name: str | None = None,
) -> PlannedSimulationExecutionInput:
    """Return the year's planned baseline, or reform, scoped to one region group.

    It is one part of the country's run as its part worker calculates it, so
    it has the part output plan (``segment_part_output_plan``). The run is on
    the default dataset, or on ``dataset_name``, as for a UK-wide run on the
    dense local-area dataset.
    """
    baseline, reform_input = _planned_pair(year, country, dataset_name=dataset_name)
    selected = reform_input if reform else baseline
    return selected.model_copy(
        update={
            "options": {"region_group": list(group)},
            "output_plan": segment_part_output_plan(selected.output_plan),
        }
    )


def state_planned_simulation(
    year: int,
    region: str,
    *,
    reform: bool = False,
    country: CountryId = "us",
) -> PlannedSimulationExecutionInput:
    """Return the year's planned baseline, or reform, of one state region.

    It is the request a single-state report sends: the state's region code,
    no region group, and the dataset the bundle names for states.
    """
    baseline, reform_input = _planned_pair(year, country, region)
    return reform_input if reform else baseline


def planned_region_simulation(
    year: int,
    region: str,
    *,
    reform: bool = False,
    country: CountryId = "us",
) -> PlannedSimulationExecutionInput:
    """Return the year's planned baseline, or reform, of one region of ``country``.

    It is the request a report of that region sends: its region code, no
    region group, and the dataset the bundle names for the region's type,
    or the default dataset, as for a UK nation.
    """
    baseline, reform_input = _planned_pair(year, country, region)
    return reform_input if reform else baseline


def planned_simulation(  # noqa: PLR0913  # the year, level and regions, then keyword-only choices
    year: int,
    level: DatasetLevel | str,
    region_codes: tuple[str, ...],
    *,
    reform: bool = False,
    country: CountryId = "us",
    dataset_name: str | None = None,
) -> PlannedSimulationExecutionInput:
    """Return the planned baseline, or reform, of a group, state or whole dataset.

    A ``state_group`` level scopes the country to ``region_codes``; a
    ``region_group`` level (a part of a UK-wide run) does too, on
    ``dataset_name``, the dataset of the part's year file, which it requires.
    A ``state`` level plans its one region. A ``national`` or ``local_area``
    level plans the whole country, as a UK-wide report sends it, on the
    dataset of the level's year file: the default dataset, or the dense
    dataset a local-area report names. Raises ``RuntimeError`` for a level
    the v2 cache has no key for, and ``ValueError`` for a state level given
    other than one region, a whole-dataset level given other than the
    country, or a part given no dataset.
    """
    if DatasetLevel(level) is DatasetLevel.STATE_GROUP:
        return scoped_planned_simulation(
            year, region_codes, reform=reform, country=country
        )
    if DatasetLevel(level) is DatasetLevel.REGION_GROUP:
        if dataset_name is None:
            msg = f"A {level} baseline names the dataset of its year file"
            raise ValueError(msg)
        return scoped_planned_simulation(
            year,
            region_codes,
            reform=reform,
            country=country,
            dataset_name=dataset_name,
        )
    if DatasetLevel(level) is DatasetLevel.STATE:
        if len(region_codes) != 1:
            msg = f"A state baseline names one region, not {list(region_codes)}"
            raise ValueError(msg)
        return state_planned_simulation(
            year, region_codes[0], reform=reform, country=country
        )
    if DatasetLevel(level) in WHOLE_DATASET_LEVELS:
        if region_codes != (country,):
            msg = f"A {level} baseline names {country!r}, not {list(region_codes)}"
            raise ValueError(msg)
        dataset = level_year_file(country, DatasetLevel(level), year).dataset
        baseline, reform_input = _planned_pair(year, country, dataset_name=dataset)
        return reform_input if reform else baseline
    msg = f"The {country} cache has no v2 cache key for {level} baselines"
    raise RuntimeError(msg)


def baseline_identity(
    year: int,
    region_codes: tuple[str, ...],
    *,
    country: CountryId = "us",
    level: DatasetLevel | str = DatasetLevel.STATE_GROUP,
    dataset_name: str | None = None,
) -> tuple[PlannedSimulationExecutionInput, BaselineCacheIdentity]:
    """Return a planned baseline and the identity its worker reads it under.

    ``region_codes`` are a region group's codes, a state's one region code
    with ``level`` ``state``, or the country's code with a whole-dataset
    level; a part's (``region_group``) are its group's, on ``dataset_name``.
    The region and dataset are resolved, and the identity given, by
    the rules the worker applies to the same request (``run_dataset_selection``
    and ``qualifying_cache_identity``), so the precompute writes each
    baseline under the name the worker looks it up by. Raises
    ``RuntimeError`` when those rules give the planned baseline no identity.
    """
    from policyengine_simulation_executor.spm import normalize_runtime_spm

    simulation = planned_simulation(
        year, level, region_codes, country=country, dataset_name=dataset_name
    )
    params = simulation_runtime_params(simulation)
    country_module = _country_module(country)
    region = resolve_region(
        country_module=country_module, country=country, params=params
    )
    selection = run_dataset_selection(params, region=region, simulation=simulation)
    identity = qualifying_cache_identity(
        simulation,
        resolved=load_installed_bundle(),
        run=RunScope(country=country, year=year, region=region, dataset=selection),
        # The selection the worker builds the simulation with, which names
        # the file .py saves and loads.
        spm=normalize_runtime_spm(params),
    )
    if identity is None:
        msg = (
            f"The planned {country} {year} baseline for {list(region_codes)} gets no "
            "cache identity: the precompute's and the worker's rules differ"
        )
        raise RuntimeError(msg)
    return simulation, identity


def determinism_record(baselines: Sequence[BaselinePlanEntry]) -> dict[str, Any]:
    """Return the record a passing determinism check writes for these baselines."""
    return {
        "schema": DETERMINISM_SCHEMA,
        "baselines": [entry.digest for entry in baselines],
    }


def determinism_record_path(
    baselines: Sequence[BaselinePlanEntry], country: str | None = None
) -> str:
    """Return the bucket path of the determinism record for these baselines.

    The path is named by the record's digest, so any change to the planned
    baselines needs a new passing check. ``country`` defaults to the one the
    baselines share; ``ValueError`` when there is none to take.
    """
    countries = {entry.country for entry in baselines}
    if country is None:
        if len(countries) != 1:
            msg = "A determinism record covers one country's baselines"
            raise ValueError(msg)
        (country,) = countries
    return (
        f"determinism/{country}/{canonical_digest(determinism_record(baselines))}.json"
    )


def _key_free_target_problem(
    resolved: ResolvedBundle, target: YearFileTarget
) -> str | None:
    """Return why the cache has no key for ``target``, or None when it has one."""
    if target.level is DatasetLevel.NATIONAL and target.subset is None:
        country_bundle = next(
            item for item in resolved.bundle.countries if item.country == target.country
        )
        if target.dataset != country_bundle.default_dataset:
            return f"a whole year file of {target.dataset}, not the default dataset"
        return None
    if target.level is DatasetLevel.STATE and target.subset is not None:
        return None
    if target.level is DatasetLevel.LOCAL_AREA and target.subset is None:
        country_bundle = next(
            item for item in resolved.bundle.countries if item.country == target.country
        )
        # The dense dataset the release routes UK area regions to; the
        # default dataset's whole year file is the national level's.
        if target.dataset == country_bundle.default_dataset:
            return f"a local-area year file of the default dataset {target.dataset}"
        return None
    return f"a {target.level} year file of {target.dataset}"


def _year_file_entry(
    resolved: ResolvedBundle,
    target: YearFileTarget,
    store: PrebuiltCacheStore,
) -> DatasetPlanEntry | StateDatasetPlanEntry:
    """Turn one handler year-file target into the cache's plan entry for it."""
    problem = _key_free_target_problem(resolved, target)
    if problem is not None:
        msg = f"The {target.country} cache has no v2 cache key for {problem}"
        raise RuntimeError(msg)
    country = bundle_country(target.country)
    if target.subset is None:
        identity = collect_dataset_identity(
            resolved, country=country, year=target.year, dataset=target.dataset
        )
    else:
        identity = collect_state_dataset_identity(
            resolved,
            country=country,
            year=target.year,
            dataset=target.dataset,
            state_code=target.subset.code,
            state_fips=target.subset.value,
            filter_variable=target.subset.variable,
        )
    if identity.filename != year_file_name(target):
        msg = (
            f"The cache would store {identity.filename} where the handlers look "
            f"for {year_file_name(target)}"
        )
        raise RuntimeError(msg)
    exists = store.exists(identity.store_path)
    if target.subset is None:
        return DatasetPlanEntry(
            country=target.country,
            year=target.year,
            digest=identity.digest,
            path=identity.store_path,
            filename=identity.filename,
            folder=target.folder,
            exists=exists,
        )
    return StateDatasetPlanEntry(
        country=target.country,
        year=target.year,
        state_code=target.subset.code,
        region=target.subset.region,
        dataset=target.dataset,
        digest=identity.digest,
        path=identity.store_path,
        filename=identity.filename,
        folder=target.folder,
        exists=exists,
    )


def _baseline_entries(
    prebuilt: CountryPrebuilt, year: int, store: PrebuiltCacheStore
) -> list[BaselinePlanEntry]:
    """Plan each baseline the cache precomputes for ``year``, in level order.

    Each level's baselines follow in its handler's order: for the US the
    region groups, then the states; for the UK the UK-wide run on the
    national year file, then on the local-area one, then the parts of a
    UK-wide run on each of those year files. A state's baseline is
    keyed on, and sits beside, its state year file, so the cache must build
    state year files to plan one; a whole-dataset baseline likewise sits
    beside its dataset's year file.
    """
    entries = []
    country = bundle_country(prebuilt.country)
    for level in required_baseline_levels(prebuilt.country):
        if level is DatasetLevel.STATE_GROUP:
            entries.extend(_group_baseline_entries(prebuilt, year, store, country))
        elif level is DatasetLevel.STATE:
            entries.extend(_state_baseline_entries(prebuilt, year, store, country))
        elif level in WHOLE_DATASET_LEVELS:
            entries.extend(
                _whole_dataset_baseline_entries(prebuilt, level, year, store, country)
            )
        elif level is DatasetLevel.REGION_GROUP:
            entries.extend(_part_baseline_entries(prebuilt, year, store, country))
        else:
            msg = (
                f"The {prebuilt.country} cache has no v2 cache key for {level} "
                "baselines"
            )
            raise RuntimeError(msg)
    return entries


def _group_baseline_entries(
    prebuilt: CountryPrebuilt,
    year: int,
    store: PrebuiltCacheStore,
    country: CountryId,
) -> list[BaselinePlanEntry]:
    """Plan each region group's baseline for ``year``, in partition order."""
    entries = []
    handler = prebuilt.handlers[DatasetLevel.STATE_GROUP]
    for index, target in enumerate(handler.baseline_targets(year)):
        group = tuple(target.request["region_group"])
        simulation, identity = baseline_identity(year, group, country=country)
        entries.append(
            BaselinePlanEntry(
                country=prebuilt.country,
                year=year,
                level=DatasetLevel.STATE_GROUP.value,
                segment_index=index,
                region_codes=group,
                digest=identity.digest,
                path=identity.store_path,
                filename=identity.filename,
                folder=target.year_file.folder,
                simulation_id=identity.simulation_id,
                output_plan_sha256=compute_output_plan_sha256(simulation.output_plan),
                exists=store.exists(identity.store_path),
            )
        )
    return entries


def _part_baseline_entries(
    prebuilt: CountryPrebuilt,
    year: int,
    store: PrebuiltCacheStore,
    country: CountryId,
) -> list[BaselinePlanEntry]:
    """Plan each part's current-law result for ``year``, beside its year file.

    The parts of a UK-wide run on each dataset it is split on, in the part
    level handler's order; each part's ``segment_index`` is its place among
    its own dataset's parts. Raises ``RuntimeError`` when the cache builds no
    year file of the part's dataset, or a part's identity names another year
    file than its target's.
    """
    entries = []
    next_index_by_folder: dict[str, int] = {}
    for target in prebuilt.handlers[DatasetLevel.REGION_GROUP].baseline_targets(year):
        year_file = target.year_file
        if year_file.level not in cache_year_file_levels(prebuilt.country):
            msg = (
                f"The {prebuilt.country} cache's part results need its "
                f"{year_file.level} year files, which it does not build"
            )
            raise RuntimeError(msg)
        group = tuple(target.request["region_group"])
        simulation, identity = baseline_identity(
            year,
            group,
            country=country,
            level=DatasetLevel.REGION_GROUP,
            dataset_name=year_file.dataset,
        )
        if identity.dataset != whole_year_file_identity(year_file):
            msg = (
                f"The planned {prebuilt.country} {year} part result for "
                f"{list(group)} is not keyed on its year file in {year_file.folder}"
            )
            raise RuntimeError(msg)
        segment_index = next_index_by_folder.get(year_file.folder, 0)
        next_index_by_folder[year_file.folder] = segment_index + 1
        entries.append(
            BaselinePlanEntry(
                country=prebuilt.country,
                year=year,
                level=DatasetLevel.REGION_GROUP.value,
                segment_index=segment_index,
                region_codes=group,
                digest=identity.digest,
                path=identity.store_path,
                filename=identity.filename,
                folder=year_file.folder,
                simulation_id=identity.simulation_id,
                output_plan_sha256=compute_output_plan_sha256(simulation.output_plan),
                exists=store.exists(identity.store_path),
            )
        )
    return entries


def _whole_dataset_baseline_entries(
    prebuilt: CountryPrebuilt,
    level: DatasetLevel,
    year: int,
    store: PrebuiltCacheStore,
    country: CountryId,
) -> list[BaselinePlanEntry]:
    """Plan the UK-wide baseline on each of ``level``'s year files for ``year``.

    Raises ``RuntimeError`` when the cache builds no year file of the level,
    or a baseline's identity names another year file than its target's.
    """
    if level not in cache_year_file_levels(prebuilt.country):
        msg = (
            f"The {prebuilt.country} cache's {level} baselines need its {level} "
            "year files, which it does not build"
        )
        raise RuntimeError(msg)
    entries = []
    for target in prebuilt.handlers[level].baseline_targets(year):
        region = str(target.request["region"])
        simulation, identity = baseline_identity(
            year, (region,), country=country, level=level
        )
        if identity.dataset != whole_year_file_identity(target.year_file):
            msg = (
                f"The planned {prebuilt.country} {year} {level} baseline is not "
                f"keyed on its year file in {target.year_file.folder}"
            )
            raise RuntimeError(msg)
        entries.append(
            BaselinePlanEntry(
                country=prebuilt.country,
                year=year,
                level=WHOLE_DATASET_ENTRY_LEVELS[level],
                region_codes=(region,),
                digest=identity.digest,
                path=identity.store_path,
                filename=identity.filename,
                folder=target.year_file.folder,
                simulation_id=identity.simulation_id,
                output_plan_sha256=compute_output_plan_sha256(simulation.output_plan),
                exists=store.exists(identity.store_path),
            )
        )
    return entries


def _state_baseline_entries(
    prebuilt: CountryPrebuilt,
    year: int,
    store: PrebuiltCacheStore,
    country: CountryId,
) -> list[BaselinePlanEntry]:
    """Plan each state's baseline for ``year`` on its state year file, by state code.

    Raises ``RuntimeError`` when the cache builds no state year files, or a
    state's identity names another year file than the handler's target.
    """
    if DatasetLevel.STATE not in cache_year_file_levels(prebuilt.country):
        msg = (
            f"The {prebuilt.country} cache's state baselines need its state year "
            "files, which it does not build"
        )
        raise RuntimeError(msg)
    entries = []
    handler = prebuilt.handlers[DatasetLevel.STATE]
    for target in handler.baseline_targets(year):
        subset = target.year_file.subset
        region = str(target.request["region"])
        simulation, identity = baseline_identity(
            year, (region,), country=country, level=DatasetLevel.STATE
        )
        state_dataset = identity.dataset
        if (
            subset is None
            or not isinstance(state_dataset, StateDatasetCacheIdentity)
            or state_dataset.state_code != subset.code
            or state_dataset.dataset != target.year_file.dataset
            or state_dataset.filename != year_file_name(target.year_file)
        ):
            msg = (
                f"The planned {prebuilt.country} {year} baseline for {region} is "
                "not keyed on its state year file"
            )
            raise RuntimeError(msg)
        entries.append(
            BaselinePlanEntry(
                country=prebuilt.country,
                year=year,
                level=DatasetLevel.STATE.value,
                region_codes=(region,),
                state_code=subset.code,
                digest=identity.digest,
                path=identity.store_path,
                filename=identity.filename,
                folder=target.year_file.folder,
                simulation_id=identity.simulation_id,
                output_plan_sha256=compute_output_plan_sha256(simulation.output_plan),
                exists=store.exists(identity.store_path),
            )
        )
    return entries


def plan_artifacts_impl(bucket: str, country: str = "us") -> PrecomputePlan:
    """Plan every year file and baseline the cache holds, and which the bucket has.

    The years come from the country's handler settings, the files from the
    handlers of the levels the cache covers (``cache_levels``). The plan also
    records whether a passing determinism check exists for these baselines.
    The partition digest is the US region groups' for a cache with group
    baselines, the UK's parts' (each split dataset's in turn) for one with
    part results, and an empty list's otherwise.
    """
    prebuilt = country_prebuilt(country)
    required_baseline_levels(country)
    resolved = load_installed_bundle()
    store = PrebuiltCacheStore(bucket)
    datasets: list[DatasetPlanEntry] = []
    baselines: list[BaselinePlanEntry] = []
    state_datasets: list[StateDatasetPlanEntry] = []
    for year in prebuilt.years:
        for level in cache_year_file_levels(country):
            for target in prebuilt.handlers[level].year_file_targets(year):
                entry = _year_file_entry(resolved, target, store)
                if isinstance(entry, DatasetPlanEntry):
                    datasets.append(entry)
                else:
                    state_datasets.append(entry)
        baselines.extend(_baseline_entries(prebuilt, year, store))
    return PrecomputePlan(
        years=prebuilt.years,
        datasets=tuple(datasets),
        baselines=tuple(baselines),
        state_datasets=tuple(state_datasets),
        bundle=_bundle_identity(bundle_country(country)),
        partition_sha256=canonical_digest({"groups": _planned_groups(prebuilt)}),
        determinism_verified=store.exists(determinism_record_path(baselines, country)),
    )


def _planned_groups(prebuilt: CountryPrebuilt) -> list[list[str]]:
    """Return the region groups whose current-law results the cache precomputes.

    The US region groups, or the UK's parts on each dataset they split, read
    from the first year's targets; none for a cache without either level.
    """
    baseline_levels = cache_baseline_levels(prebuilt.country)
    if DatasetLevel.STATE_GROUP in baseline_levels:
        return [list(group) for group in US_REGION_GROUPS]
    if DatasetLevel.REGION_GROUP in baseline_levels:
        return [
            list(target.request["region_group"])
            for target in prebuilt.handlers[DatasetLevel.REGION_GROUP].baseline_targets(
                prebuilt.years[0]
            )
        ]
    return []


def expected_cache_contents(country: str) -> dict[str, Any]:
    """Return the years and counts the cache holds, and whether it has state baselines.

    The image download step and the deployed worker's check require exactly
    these. They come from the handler settings and the cache's levels, and
    never load the country model: the deploying machine computes them.
    Year files here are whole-dataset ones (the manifest's ``dataset``
    entries), and baselines the region groups' and whole datasets' (its
    ``baseline`` entries). Listing the states needs the country model, so
    state files and state baselines are counted per state by the worker
    check; ``state_baselines`` says whether the download step must find one
    state baseline beside each state year file, or none.
    """
    prebuilt = country_prebuilt(country)
    baseline_levels = required_baseline_levels(country)
    years = list(prebuilt.years)
    year_file_count = sum(len(whole_year_file_targets(country, year)) for year in years)
    baseline_count = sum(
        len(prebuilt.handlers[level].baseline_targets(year))
        for level in baseline_levels
        if level is not DatasetLevel.STATE
        for year in years
    )
    return {
        "years": years,
        "artifact_counts": {"dataset": year_file_count, "baseline": baseline_count},
        "state_baselines": DatasetLevel.STATE in baseline_levels,
    }


def select_work(plan: PrecomputePlan) -> WorkSelection:
    """Select only missing files: a stored cache file is never replaced."""
    return WorkSelection(
        datasets=tuple(entry for entry in plan.datasets if not entry.exists),
        baselines=tuple(entry for entry in plan.baselines if not entry.exists),
        state_datasets=tuple(
            entry for entry in plan.state_datasets if not entry.exists
        ),
    )
