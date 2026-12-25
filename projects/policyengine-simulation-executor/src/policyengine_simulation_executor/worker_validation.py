"""Bounded validation for a deployed API v2 country worker."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from policyengine_simulation_executor.installed_bundle import load_installed_bundle
from policyengine_simulation_executor.prebuilt_cache import state_sources
from policyengine_simulation_executor.prebuilt_cache.cache_levels import (
    cache_baseline_levels,
    cache_year_file_levels,
)
from policyengine_simulation_executor.prebuilt_cache.levels import DatasetLevel
from policyengine_simulation_executor.prebuilt_cache.models import CacheManifest
from policyengine_simulation_executor.prebuilt_cache.precompute_planning import (
    WHOLE_DATASET_LEVELS,
    baseline_identity,
    country_prebuilt,
    expected_cache_contents,
    scoped_planned_simulation,
    state_planned_simulation,
)
from policyengine_simulation_executor.release_bundle import (
    resolve_local_bundle_dataset_path,
)
from policyengine_simulation_executor.run_execution.dependencies import (
    SIMULATION_OUTPUT_BUCKET_ENV,
)
from policyengine_simulation_executor.run_execution.partition import (
    US_REGION_GROUPS,
)
from policyengine_simulation_executor.run_execution.simulation import (
    calculate_simulation_frames,
)
from policyengine_simulation_executor.simulation_runtime import (
    normalise_policy,
    resolve_data_folder,
)

if TYPE_CHECKING:
    from policyengine_simulation_contract.installed_bundle import CountryId
    from policyengine_simulation_contract.run_contracts import (
        PlannedSimulationExecutionInput,
    )

REQUIRED_SECRET_ALTERNATIVES = (
    ("HUGGING_FACE_TOKEN",),
    (
        "GOOGLE_APPLICATION_CREDENTIALS_JSON",
        "GCP_CREDENTIALS_JSON",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ),
    ("V2_RUN_INPUT_BUCKET",),
    # A report run's workers keep their simulation output files there.
    (SIMULATION_OUTPUT_BUCKET_ENV,),
)

US_VALIDATION_REFORM = {
    "gov.irs.credits.ctc.amount.base[0].amount": {"2026-01-01.2100-12-31": 3_000}
}


def _require_secret_environment(environment: Mapping[str, str]) -> None:
    for alternatives in REQUIRED_SECRET_ALTERNATIVES:
        if not any(environment.get(name) for name in alternatives):
            raise RuntimeError(
                "API v2 worker is missing required secret values: "
                + " or ".join(alternatives)
            )


def _resolve_installed_dataset_path(country: CountryId) -> str | None:
    return resolve_local_bundle_dataset_path(country, None)


def _check_dataset_access(path: str, expected_sha256: str) -> None:
    dataset_path = Path(path)
    digest = sha256()
    with dataset_path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if dataset_path.stat().st_size == 0:
        msg = "API v2 installed dataset artifact is empty"
        raise RuntimeError(msg)
    if digest.hexdigest() != expected_sha256:
        msg = "API v2 installed dataset artifact digest differs"
        raise RuntimeError(msg)


def _run_non_serving_calculation(country: CountryId) -> None:
    country_module = import_module(f"policyengine.tax_benefit_models.{country}")
    people = [{"age": 40, "employment_income": 50_000}]
    extra_variables = ["household_net_income"]
    options: dict[str, Any] = {}
    if country == "us":
        people = [
            {
                "age": 40,
                "employment_income": 50_000,
                "is_tax_unit_head": True,
            },
            {"age": 10, "is_tax_unit_dependent": True},
        ]
        extra_variables.append("ctc")
        options["spm"] = {"geography_kind": "national"}
        options["reform"] = normalise_policy(US_VALIDATION_REFORM)
    result = country_module.calculate_household(
        people=people,
        year=2026,
        extra_variables=extra_variables,
        **options,
    )
    household = getattr(result, "household", None)
    if not isinstance(household, Mapping) or "household_net_income" not in household:
        msg = "API v2 validation calculation returned no net income"
        raise RuntimeError(msg)
    if country == "us":
        tax_unit = getattr(result, "tax_unit", None)
        if not isinstance(tax_unit, Mapping) or not isinstance(
            tax_unit.get("ctc"), (int, float)
        ):
            msg = "API v2 validation reform returned no CTC value"
            raise RuntimeError(msg)


def _check_uk_local_authority_resources() -> None:
    from policyengine_simulation_executor.uk_local_authority_metadata import (  # noqa: PLC0415  # the UK metadata module is not loaded at import; loaded per call
        load_uk_local_authority_resources,
    )

    resources = load_uk_local_authority_resources()
    for boundary_version in resources.codes:
        resources.names_for(boundary_version)


def _check_uk_local_authority_dataset(dataset_path: str) -> None:
    from policyengine_simulation_executor.uk_local_authority_metadata import (  # noqa: PLC0415  # resolved per call so tests can patch uk_local_authority_metadata
        detect_uk_local_authority_metadata_from_hdf,
        uk_area_regions_routed,
        uk_hdf_household_has_local_authority_codes,
    )

    _check_uk_local_authority_resources()
    # A national default may carry no area codes only when the bundle routes
    # constituency and local-authority regions to another dataset; anything
    # else is checked exactly as before.
    if uk_area_regions_routed() and not uk_hdf_household_has_local_authority_codes(
        dataset_path
    ):
        return
    detect_uk_local_authority_metadata_from_hdf(dataset_path)


# The country whose cache a call checks when it names none: each worker image
# holds its own country's v2 cache, and the US checks predate the UK's.
CACHE_COUNTRY = "us"


def expected_state_dataset_count(country: str = CACHE_COUNTRY) -> int:
    """Return how many state dataset files the installed bundle's cache holds.

    One per precomputed year for each US state the state handler builds a
    file for (each state region on a non-default dataset); none when every
    state uses the default dataset or the cache bakes no state files, as for
    the UK.
    """
    if DatasetLevel.STATE not in cache_year_file_levels(country):
        return 0
    prebuilt = country_prebuilt(country)
    handler = prebuilt.handlers[DatasetLevel.STATE]
    return sum(len(handler.year_file_targets(year)) for year in prebuilt.years)


def expected_state_baseline_count(country: str = CACHE_COUNTRY) -> int:
    """Return how many state baseline files the installed bundle's cache holds.

    One per precomputed year for each state the state handler precomputes a
    baseline for (one per state file); none when the cache precomputes no
    state baselines, as for the UK.
    """
    if DatasetLevel.STATE not in cache_baseline_levels(country):
        return 0
    prebuilt = country_prebuilt(country)
    handler = prebuilt.handlers[DatasetLevel.STATE]
    return sum(len(handler.baseline_targets(year)) for year in prebuilt.years)


def _require_installed_artifacts(
    manifest: CacheManifest,
    data_folder: Path,
    *,
    state_dataset_count: int,
    state_baseline_count: int,
    country: str = CACHE_COUNTRY,
) -> None:
    """Require the expected number of listed files and every state file on disk."""
    counts = expected_cache_contents(country)["artifact_counts"]
    if (
        len(manifest.artifacts)
        != sum(counts.values()) + state_dataset_count + state_baseline_count
    ):
        msg = "installed prebuilt cache artifact count differs"
        raise RuntimeError(msg)
    for item in manifest.artifacts:
        if (
            item.type in {"state_dataset", "state_baseline"}
            and not (data_folder / item.folder / item.filename).is_file()
        ):
            kind = item.type.replace("_", " ")
            msg = f"installed API v2 {kind} file is missing: {item.path}"
            raise RuntimeError(msg)


def _check_installed_cache(
    expected_manifest_sha256: str, country: str = CACHE_COUNTRY
) -> dict[str, Any]:
    """Validate the baked manifest of ``country``'s cache and require real cache hits.

    A US cache's first-year group baseline, and first state baseline when it
    holds state baselines, must load as hits; a UK cache's first-year
    UK-wide baselines, the national one and then the local-area one, and the
    first part result on each dataset a UK-wide run is split on.
    """
    data_folder = Path(resolve_data_folder())
    manifest_path = data_folder / ".prebuilt-cache-manifest.json"
    payload = manifest_path.read_bytes()
    if sha256(payload).hexdigest() != expected_manifest_sha256:
        msg = "installed prebuilt cache manifest digest differs"
        raise RuntimeError(msg)
    manifest = CacheManifest.model_validate_json(payload)
    if manifest.country != country:
        msg = f"installed prebuilt cache is {manifest.country}'s, not {country}'s"
        raise RuntimeError(msg)
    years = tuple(expected_cache_contents(country)["years"])
    if manifest.years != years:
        msg = "installed prebuilt cache years differ"
        raise RuntimeError(msg)
    _require_installed_artifacts(
        manifest,
        data_folder,
        state_dataset_count=expected_state_dataset_count(country),
        state_baseline_count=expected_state_baseline_count(country),
        country=country,
    )
    if country != CACHE_COUNTRY:
        return _check_whole_dataset_probes(
            manifest, data_folder, expected_manifest_sha256, country=country
        )
    # The deploy check probes the first year's first group baseline, and its
    # first state baseline when the cache holds state baselines.
    probe_year = years[0]
    group_probe = next(
        item
        for item in manifest.artifacts
        if item.type == "baseline" and item.year == probe_year
    )
    _require_probe_hit(
        data_folder / group_probe.folder / group_probe.filename,
        group_probe.content_sha256,
        scoped_planned_simulation(probe_year, US_REGION_GROUPS[0]),
    )
    state_probe = next(
        (
            item
            for item in manifest.artifacts
            if item.type == "state_baseline" and item.year == probe_year
        ),
        None,
    )
    if state_probe is not None:
        _require_probe_hit(
            data_folder / state_probe.folder / state_probe.filename,
            state_probe.content_sha256,
            state_planned_simulation(probe_year, state_probe.region),
        )
    return _cache_release_summary(manifest, expected_manifest_sha256)


def _check_whole_dataset_probes(
    manifest: CacheManifest,
    data_folder: Path,
    manifest_sha256: str,
    *,
    country: str,
) -> dict[str, Any]:
    """Require each first-year probe of a whole-dataset cache to load as a hit.

    For the UK: the UK-wide run on the national year file, then on the dense
    local-area one, then the first part of a UK-wide run on each dataset it is
    split on. Each is found in the manifest by the identity its run looks its
    result up under, since a dataset's UK-wide and part results share its
    folder. Returns the cache's digest, years and file counts.
    """
    probe_year = manifest.years[0]
    bundle_country = cast("CountryId", country)
    for level, region_codes, dataset_name in _whole_dataset_probes(country, probe_year):
        simulation, identity = baseline_identity(
            probe_year,
            region_codes,
            country=bundle_country,
            level=level,
            dataset_name=dataset_name,
        )
        probe = next(
            (
                item
                for item in manifest.artifacts
                if item.type == "baseline" and item.identity_digest == identity.digest
            ),
            None,
        )
        if probe is None:
            msg = (
                f"installed prebuilt cache lists no {probe_year} {level} baseline "
                f"for {list(region_codes)}"
            )
            raise RuntimeError(msg)
        _require_probe_hit(
            data_folder / probe.folder / probe.filename,
            probe.content_sha256,
            simulation,
        )
    return {
        "manifest_sha256": manifest_sha256,
        "years": list(manifest.years),
        "dataset_count": sum(item.type == "dataset" for item in manifest.artifacts),
        "baseline_count": sum(item.type == "baseline" for item in manifest.artifacts),
    }


def _whole_dataset_probes(
    country: str, year: int
) -> list[tuple[DatasetLevel, tuple[str, ...], str | None]]:
    """Return each probe's level, region codes and part dataset, in probe order.

    Every UK-wide baseline of the whole-dataset levels, then the first part
    of each year file the part level plans parts on, with that file's dataset.
    """
    prebuilt = country_prebuilt(country)
    probes: list[tuple[DatasetLevel, tuple[str, ...], str | None]] = []
    part_folders: set[str] = set()
    for level in cache_baseline_levels(country):
        for target in prebuilt.handlers[level].baseline_targets(year):
            if level in WHOLE_DATASET_LEVELS:
                probes.append((level, (str(target.request["region"]),), None))
            elif (
                level is DatasetLevel.REGION_GROUP
                and target.year_file.folder not in part_folders
            ):
                part_folders.add(target.year_file.folder)
                probes.append(
                    (
                        level,
                        tuple(target.request["region_group"]),
                        target.year_file.dataset,
                    )
                )
    return probes


def _require_probe_hit(
    path: Path, content_sha256: str, simulation: PlannedSimulationExecutionInput
) -> None:
    """Require a baked baseline file's digest, and that its run loads it as a hit."""
    _check_dataset_access(str(path), content_sha256)
    calculation = calculate_simulation_frames(simulation)
    if calculation.cache_outcome != "hit":
        msg = "deployed prebuilt cache probe did not load a cache hit"
        raise RuntimeError(msg)


def _cache_release_summary(
    manifest: CacheManifest, manifest_sha256: str
) -> dict[str, Any]:
    """Return the US cache a worker reports: its digest, years and file counts.

    Only national datasets and the region groups' baselines are counted, the
    fields of ``PrebuiltCacheRelease``; state datasets and state baselines
    are not reported. The summary is the worker's own report: the release
    check compares only its digest, and records no cache in the version
    manifest, so the counts may differ from the model's fixed ones.
    """
    return {
        "manifest_sha256": manifest_sha256,
        "partition_sha256": manifest.partition_sha256,
        "years": list(manifest.years),
        "segment_count": len(US_REGION_GROUPS),
        "dataset_count": sum(item.type == "dataset" for item in manifest.artifacts),
        "baseline_count": sum(item.type == "baseline" for item in manifest.artifacts),
    }


def _check_state_sources(bucket: str) -> None:
    """Require each state's source file in ``bucket``, with this worker's access."""
    missing = state_sources.missing_state_sources(bucket)
    if missing:
        msg = "the state source bucket has no file for: " + ", ".join(missing)
        raise RuntimeError(msg)


@dataclass(frozen=True)
class WorkerValidationSeams:
    """What worker validation reads and runs; the defaults inspect this worker.

    ``environment`` defaults to the process environment. The checks default
    to the installed dataset path, a streamed digest of that dataset, a
    non-serving household calculation, the UK local-authority resources, the
    US states' source files in the bucket the image names, and the installed
    prebuilt cache.
    """

    environment: Mapping[str, str] | None = None
    dataset_path_resolver: Callable[[CountryId], str | None] = (
        _resolve_installed_dataset_path
    )
    dataset_check: Callable[[str, str], None] = _check_dataset_access
    calculation_check: Callable[[CountryId], None] = _run_non_serving_calculation
    local_authority_resource_check: Callable[[str], None] = (
        _check_uk_local_authority_dataset
    )
    state_source_check: Callable[[str], None] = _check_state_sources
    cache_check: Callable[[str, CountryId], dict[str, Any]] = _check_installed_cache


def validate_country_worker(
    *,
    country: CountryId,
    expected_bundle_manifest_sha256: str,
    expected_cache_manifest_sha256: str | None = None,
    seams: WorkerValidationSeams | None = None,
) -> dict[str, Any]:
    """Validate imports, installed bundle, secrets, data, and calculation."""
    seams = seams or WorkerValidationSeams()
    environment = seams.environment
    runtime_environment = environment if environment is not None else os.environ
    _require_secret_environment(runtime_environment)
    # Import the same typed persistence package and coordinator modules loaded
    # by a real report run before publishing the manifest.
    import_module("policyengine_simulation_persistence.worker_stores")
    import_module("policyengine_simulation_executor.run_execution")
    resolved = load_installed_bundle()
    if resolved.bundle_manifest_sha256 != expected_bundle_manifest_sha256:
        msg = "installed PolicyEngine.py bundle digest differs from deployment input"
        raise RuntimeError(msg)
    try:
        country_bundle = next(
            item for item in resolved.bundle.countries if item.country == country
        )
    except StopIteration:
        msg = f"installed PolicyEngine.py bundle does not support {country!r}"
        raise RuntimeError(msg) from None
    import_module(f"policyengine.tax_benefit_models.{country}")
    installed_dataset_path = seams.dataset_path_resolver(country)
    if installed_dataset_path is None:
        msg = f"installed certified dataset is unavailable for {country!r}"
        raise RuntimeError(msg)
    selected_dataset = next(
        dataset
        for dataset in country_bundle.datasets
        if dataset.identity == country_bundle.default_dataset
    )
    seams.dataset_check(installed_dataset_path, selected_dataset.sha256)
    if country == "uk":
        seams.local_authority_resource_check(installed_dataset_path)
    if country == "us":
        # A state or district run in a year the cache has no file for
        # downloads its state's source file from this bucket.
        bucket = runtime_environment.get(state_sources.STATE_SOURCE_BUCKET_ENV)
        if not bucket:
            msg = (
                "API v2 US worker image does not name the state source bucket; "
                f"set {state_sources.STATE_SOURCE_BUCKET_ENV}"
            )
            raise RuntimeError(msg)
        seams.state_source_check(bucket)
    seams.calculation_check(country)
    cache = None
    if expected_cache_manifest_sha256:
        cache = seams.cache_check(expected_cache_manifest_sha256, country)
    return {
        "validated": True,
        "country": country,
        "policyengine_version": resolved.bundle.policyengine_version,
        "country_package_name": country_bundle.country_package_name,
        "country_package_version": country_bundle.country_package_version,
        "dataset_identity": country_bundle.default_dataset,
        "dataset_uri": country_bundle.default_dataset_uri,
        "data_artifact_revision": country_bundle.data_artifact_revision,
        "bundle_manifest_sha256": resolved.bundle_manifest_sha256,
        "cache": cache,
    }
