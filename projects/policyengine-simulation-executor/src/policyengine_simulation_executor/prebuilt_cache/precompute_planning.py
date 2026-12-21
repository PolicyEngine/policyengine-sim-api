"""Plan the prebuilt cache through the level handlers: targets, identities and work.

The level handlers (``levels``) say which year files and baselines a country
builds for each year and where the image keeps them; ``cache_levels`` says
which of those levels this cache covers. This module turns each target into
the cache's own file identity and records whether the bucket holds it. The
planned simulations and their identities are in ``planned_simulations``, and
are importable from here too.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from policyengine_simulation_contract.run_contracts import (
    compute_output_plan_sha256,
)

from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.run_execution.partition import US_REGION_GROUPS
from policyengine_simulation_executor.run_execution.worker_inputs import (
    simulation_runtime_params,
)

from .cache_levels import (
    WHOLE_DATASET_LEVELS,
    cache_baseline_levels,
    cache_year_file_levels,
)
from .keys import (
    StateDatasetCacheIdentity,
    canonical_digest,
    collect_dataset_identity,
    collect_state_dataset_identity,
)
from .levels import (
    CountryPrebuilt,
    DatasetLevel,
    YearFileTarget,
    year_file_name,
)
from .models import (
    BaselinePlanEntry,
    DatasetPlanEntry,
    PrecomputePlan,
    StateDatasetPlanEntry,
    WorkSelection,
)
from .planned_simulations import (
    WHOLE_DATASET_ENTRY_LEVELS,
    baseline_identity,
    bundle_country,
    cache_bundle_identity,
    country_prebuilt,
    level_year_file,
    planned_pair,
    planned_region_simulation,
    planned_simulation,
    required_baseline_levels,
    scoped_planned_simulation,
    state_planned_simulation,
    whole_year_file_identity,
    whole_year_file_target,
    whole_year_file_targets,
)
from .store import PrebuiltCacheStore

if TYPE_CHECKING:
    from collections.abc import Sequence

    from policyengine_simulation_contract.installed_bundle import (
        CountryId,
        ResolvedBundle,
    )


__all__ = [
    "DETERMINISM_SCHEMA",
    "US_REGION_GROUPS",
    "WHOLE_DATASET_ENTRY_LEVELS",
    "WHOLE_DATASET_LEVELS",
    "baseline_identity",
    "bundle_country",
    "cache_bundle_identity",
    "country_prebuilt",
    "determinism_record",
    "determinism_record_path",
    "expected_cache_contents",
    "level_year_file",
    "plan_artifacts_impl",
    "planned_pair",
    "planned_region_simulation",
    "planned_simulation",
    "required_baseline_levels",
    "scoped_planned_simulation",
    "select_work",
    "simulation_runtime_params",
    "state_planned_simulation",
    "whole_year_file_identity",
    "whole_year_file_target",
    "whole_year_file_targets",
]

DETERMINISM_SCHEMA = "repeat-check-1"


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
        bundle=cache_bundle_identity(bundle_country(country)),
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
