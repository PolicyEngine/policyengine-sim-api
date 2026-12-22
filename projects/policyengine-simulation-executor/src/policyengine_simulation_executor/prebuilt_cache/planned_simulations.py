"""The simulations the prebuilt cache plans, and the identities they are cached under.

Each country's prebuilt settings and whole-dataset year files, the planned
current-law simulation of each level and scope (a group, a state, a region or
a whole dataset), and the cache identity its result is stored under, which a
worker computes for the same simulation to find it. ``precompute_planning``
builds the cache's plan from these and re-exports them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast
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
    collect_dataset_identity,
)
from .levels import (
    CountryPrebuilt,
    DatasetLevel,
    RunScope,
    YearFileTarget,
    prebuilt_for,
)
from .models import (
    CacheBundleIdentity,
)

if TYPE_CHECKING:
    from policyengine_simulation_contract.installed_bundle import (
        CountryId,
    )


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


def cache_bundle_identity(country: CountryId) -> CacheBundleIdentity:
    """Return the installed bundle's versions and data for ``country``.

    The plan records them, so a manifest names the bundle it was built from.
    """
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


def planned_pair(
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
    baseline, reform_input = planned_pair(year, country, dataset_name=dataset_name)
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
    baseline, reform_input = planned_pair(year, country, region)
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
    baseline, reform_input = planned_pair(year, country, region)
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
        baseline, reform_input = planned_pair(year, country, dataset_name=dataset)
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
