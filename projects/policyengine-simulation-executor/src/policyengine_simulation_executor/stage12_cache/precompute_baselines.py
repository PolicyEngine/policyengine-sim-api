"""Compute the Stage 12 cache's baselines, and check that they are deterministic."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING

from policyengine_simulation_executor import simulation_runtime
from policyengine_simulation_executor.stage12_bundle import load_stage12_bundle
from policyengine_simulation_executor.stage12_runtime import (
    simulation as stage12_simulation,
)
from policyengine_simulation_executor.stage12_runtime.cached_simulation import CACHE_HIT

from .keys import collect_dataset_identity, collect_state_dataset_identity
from .levels import DatasetLevel, handler_for
from .models import (
    STATE_BASELINE_LEVEL,
    WHOLE_DATASET_BASELINE_LEVELS,
    BaselineBuildResult,
    BaselinePlanEntry,
    DeterminismVerdict,
    PrecomputePlan,
)
from .precompute_planning import (
    baseline_identity,
    bundle_country,
    determinism_record,
    determinism_record_path,
    planned_simulation,
    scoped_planned_simulation,
    state_planned_simulation,
    whole_year_file_identity,
    whole_year_file_target,
)
from .store import Stage12CacheStore

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pandas as pd
    from policyengine_simulation_contract.stage12_execution import (
        PlannedSimulationExecutionInput,
    )

    from .keys import Stage12DatasetCacheIdentity, Stage12StateDatasetCacheIdentity


def _baseline_folder(expected: BaselinePlanEntry) -> Path:
    """Return the prebuilt folder of a baseline and the year file it is computed on."""
    return Path(simulation_runtime.resolve_data_folder()) / expected.folder


def _planned_side(
    expected: BaselinePlanEntry, *, reform: bool = False
) -> PlannedSimulationExecutionInput:
    """Return the planned baseline, or reform, of a planned baseline at its level.

    A group's or a state's is planned as before the UK cache; a whole
    dataset's (the UK's) by its level handler's year file.
    """
    country = bundle_country(expected.country)
    if expected.level in WHOLE_DATASET_BASELINE_LEVELS:
        return planned_simulation(
            expected.year,
            expected.level,
            tuple(expected.region_codes),
            reform=reform,
            country=country,
        )
    if expected.level == STATE_BASELINE_LEVEL:
        (region,) = expected.region_codes
        return state_planned_simulation(
            expected.year, region, reform=reform, country=country
        )
    return scoped_planned_simulation(
        expected.year, tuple(expected.region_codes), reform=reform, country=country
    )


def _year_file_identity(
    expected: BaselinePlanEntry,
) -> Stage12DatasetCacheIdentity | Stage12StateDatasetCacheIdentity:
    """Return the identity of the year file a planned baseline is computed on.

    The default dataset's year file for a group; for a whole-dataset level,
    the year file the handlers plan in the baseline's folder; for a state,
    the state year file its handler targets. Raises ``RuntimeError`` when
    the handlers target no such year file.
    """
    resolved = load_stage12_bundle()
    country = bundle_country(expected.country)
    if expected.level in WHOLE_DATASET_BASELINE_LEVELS:
        return whole_year_file_identity(
            whole_year_file_target(expected.country, expected.year, expected.folder)
        )
    if expected.level != STATE_BASELINE_LEVEL:
        return collect_dataset_identity(resolved, country=country, year=expected.year)
    target = next(
        (
            target
            for target in handler_for(
                expected.country, DatasetLevel.STATE
            ).year_file_targets(expected.year)
            if target.subset is not None and target.subset.code == expected.state_code
        ),
        None,
    )
    if target is None or target.subset is None:
        msg = (
            f"No {expected.country} {expected.year} state year file is targeted "
            f"for {expected.state_code}"
        )
        raise RuntimeError(msg)
    return collect_state_dataset_identity(
        resolved,
        country=country,
        year=expected.year,
        dataset=target.dataset,
        state_code=target.subset.code,
        state_fips=target.subset.value,
        filter_variable=target.subset.variable,
    )


def _ensure_year_file(bucket: str, expected: BaselinePlanEntry) -> None:
    """Download the baseline's year file into its prebuilt folder unless it is there.

    The default dataset's year file for a group, the dataset's own for a
    whole-dataset level, the state's year file for a state. The worker's
    prebuilt-folder lookup then loads it from that folder, and .py saves the
    computed baseline beside it.
    """
    identity = _year_file_identity(expected)
    local_path = _baseline_folder(expected) / identity.filename
    if not local_path.exists():
        Stage12CacheStore(bucket).download_file(identity.store_path, local_path)


def compute_baseline_impl(
    bucket: str, expected: BaselinePlanEntry
) -> BaselineBuildResult:
    """Calculate one planned baseline and upload the file .py saved.

    Raises ``RuntimeError`` when the runtime identity differs from the plan,
    when .py saved no file under the planned name, or when the cache path
    already holds other data.
    """
    simulation, identity = baseline_identity(
        expected.year,
        tuple(expected.region_codes),
        country=bundle_country(expected.country),
        level=expected.level,
    )
    if identity.store_path != expected.path:
        msg = "planned and runtime Stage 12 baseline identities differ"
        raise RuntimeError(msg)
    _ensure_year_file(bucket, expected)
    started = time.monotonic()
    stage12_simulation.calculate_simulation_frames(simulation)
    local_path = _baseline_folder(expected) / identity.filename
    if not local_path.exists():
        msg = (
            f"Stage 12 baseline calculation produced no cache file {identity.filename}"
        )
        raise RuntimeError(msg)
    uploaded, stored = Stage12CacheStore(bucket).upload_file(expected.path, local_path)
    return BaselineBuildResult(
        **stored.model_dump(),
        year=expected.year,
        segment_index=expected.segment_index,
        simulation_id=expected.simulation_id,
        cache_outcome="miss",
        uploaded=uploaded,
        compute_seconds=round(time.monotonic() - started, 1),
    )


def _frame_differences(
    cached: Mapping[str, pd.DataFrame], fresh: Mapping[str, pd.DataFrame]
) -> list[str]:
    """Describe every entity and column where two sets of frames differ, in order."""
    differences = []
    for entity in sorted(set(cached) | set(fresh)):
        left = cached.get(entity)
        right = fresh.get(entity)
        if left is None or right is None:
            differences.append(f"{entity}: missing on one side")
            continue
        for column in sorted(set(left) | set(right)):
            if column not in left or column not in right:
                differences.append(f"{entity}.{column}: only on one side")
            elif str(left[column].dtype) != str(right[column].dtype):
                differences.append(f"{entity}.{column}: dtype differs")
            elif not left[column].equals(right[column]):
                differences.append(f"{entity}.{column}: values differ")
    return differences


def verify_determinism_impl(
    bucket: str, plan: PrecomputePlan, *probes: BaselinePlanEntry
) -> DeterminismVerdict:
    """Compare stored baselines with fresh calculations; record a pass if all match.

    Each probe's stored file must load as a cache hit and equal a fresh
    calculation of the same request. The pass for ``plan`` is written only
    when every probe matches, so a later run can't skip a probe that failed.
    Raises ``RuntimeError`` for no probes, a probe that is not planned, or a
    stored file that did not load.
    """
    if not probes:
        msg = "Stage 12 determinism check has no probe"
        raise RuntimeError(msg)
    if any(probe not in plan.baselines for probe in probes):
        msg = "Stage 12 determinism probe is not a planned baseline"
        raise RuntimeError(msg)
    differences = []
    for probe in probes:
        differences.extend(
            f"{_probe_label(probe)}: {difference}" if len(probes) > 1 else difference
            for difference in _probe_differences(bucket, probe)
        )
    if not differences:
        Stage12CacheStore(bucket).write_json(
            determinism_record_path(plan.baselines),
            determinism_record(plan.baselines),
        )
    return DeterminismVerdict(
        equal=not differences,
        differences=tuple(differences[:50]),
    )


def _probe_label(probe: BaselinePlanEntry) -> str:
    """Name a probe in a difference: its year and region group or state.

    A whole-dataset probe adds its level, since the UK-wide run's national
    and local-area baselines share the region code.
    """
    label = f"{probe.year} {'+'.join(probe.region_codes)}"
    if probe.level in WHOLE_DATASET_BASELINE_LEVELS:
        return f"{label} ({probe.level})"
    return label


def _probe_differences(bucket: str, expected: BaselinePlanEntry) -> list[str]:
    """Load one stored baseline as a hit and list how it differs from a fresh run."""
    baseline = _planned_side(expected)
    reform = _planned_side(expected, reform=True)
    _ensure_year_file(bucket, expected)
    local_path = _baseline_folder(expected) / expected.filename
    if not local_path.exists():
        Stage12CacheStore(bucket).download_file(expected.path, local_path)
    cached_calculation = stage12_simulation.calculate_simulation_frames(baseline)
    if cached_calculation.cache_outcome != CACHE_HIT:
        msg = (
            "Stage 12 determinism check did not load the stored baseline "
            f"(cache outcome {cached_calculation.cache_outcome})"
        )
        raise RuntimeError(msg)
    fresh = stage12_simulation.calculate_simulation_frames(reform).frames
    return _frame_differences(cached_calculation.frames, fresh)
