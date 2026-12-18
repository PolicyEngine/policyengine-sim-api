"""Tests for bounded Stage 12 deployed-worker validation."""

from __future__ import annotations

import json
from hashlib import sha256
from types import SimpleNamespace

import pytest
from fixtures import v2_cache_uk_inputs as uk_inputs
from fixtures.v2_cache_uk_inputs import install_v2_cache_uk_inputs, outcome_of
from policyengine_simulation_executor.stage12_bundle import load_stage12_bundle
from policyengine_simulation_executor.stage12_worker_validation import (
    WorkerValidationSeams,
    _run_non_serving_calculation,
    validate_country_worker,
)


def _environment() -> dict[str, str]:
    return {
        "HUGGING_FACE_TOKEN": "test-token",
        "GOOGLE_APPLICATION_CREDENTIALS_JSON": "{}",
        "STAGE12_DATABASE_URL": "postgresql://runtime:secret@db.example/postgres",
        "V2_RUN_INPUT_BUCKET": "policyengine-stage12-staging",
        "V2_SIMULATION_OUTPUT_BUCKET": "policyengine-v2-staging-simulation-outputs",
    }


def test_validation_checks_dataset_and_non_serving_calculation() -> None:
    resolved = load_stage12_bundle()
    datasets: list[tuple[str, str]] = []
    countries: list[str] = []

    result = validate_country_worker(
        country="us",
        expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
        seams=WorkerValidationSeams(
            environment=_environment(),
            dataset_path_resolver=lambda _: "/installed/populace_us_2024.h5",
            dataset_check=lambda path, digest: datasets.append((path, digest)),
            calculation_check=countries.append,
            cache_check=lambda digest, _country: {"manifest_sha256": digest},
        ),
    )

    assert result["validated"] is True
    assert result["bundle_manifest_sha256"] == resolved.bundle_manifest_sha256
    country_bundle = next(
        item for item in resolved.bundle.countries if item.country == "us"
    )
    expected_dataset = next(
        dataset
        for dataset in country_bundle.datasets
        if dataset.identity == country_bundle.default_dataset
    )
    assert datasets == [("/installed/populace_us_2024.h5", expected_dataset.sha256)]
    assert countries == ["us"]
    assert result["cache"] is None


def test_non_serving_us_calculation_supports_national_spm() -> None:
    """The deployed-worker check invents no county for its synthetic household."""
    _run_non_serving_calculation("us")


def test_non_serving_us_calculation_selects_national_without_county(
    monkeypatch,
) -> None:
    calls: list[dict] = []

    def calculate_household(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(
            household={"household_net_income": 1},
            tax_unit={"ctc": 1},
        )

    monkeypatch.setattr(
        "policyengine_simulation_executor.stage12_worker_validation.import_module",
        lambda _: SimpleNamespace(calculate_household=calculate_household),
    )

    _run_non_serving_calculation("us")

    assert calls[0]["spm"] == {"geography_kind": "national"}
    assert "household" not in calls[0]


def test_us_validation_preserves_the_frontend_reform_interval(monkeypatch) -> None:
    from policyengine_simulation_executor import stage12_worker_validation

    received = {}

    def calculate_household(**kwargs):
        received.update(kwargs)
        return SimpleNamespace(
            household={"household_net_income": 50_000},
            tax_unit={"ctc": 3_000},
        )

    monkeypatch.setattr(
        stage12_worker_validation,
        "import_module",
        lambda _: SimpleNamespace(calculate_household=calculate_household),
    )

    _run_non_serving_calculation("us")

    assert received["reform"] == {
        # The current wrapper compiles the complete interval; do not discard
        # its end date while passing the front-end reform to calculate_household.
        "gov.irs.credits.ctc.amount.base[0].amount": {"2026-01-01.2100-12-31": 3_000}
    }
    assert received["people"][1]["is_tax_unit_dependent"] is True
    assert "ctc" in received["extra_variables"]


def test_uk_validation_loads_packaged_local_authority_resources() -> None:
    resolved = load_stage12_bundle()
    checks: list[str] = []

    result = validate_country_worker(
        country="uk",
        expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
        seams=WorkerValidationSeams(
            environment=_environment(),
            dataset_path_resolver=lambda _: "/installed/enhanced_frs_2024_25.h5",
            dataset_check=lambda *_: None,
            calculation_check=lambda _: None,
            local_authority_resource_check=checks.append,
        ),
    )

    assert result["validated"] is True
    assert checks == ["/installed/enhanced_frs_2024_25.h5"]


def test_validation_rejects_digest_mismatch_before_dataset_access() -> None:
    accessed: list[str] = []
    with pytest.raises(RuntimeError, match="digest differs"):
        validate_country_worker(
            country="us",
            expected_bundle_manifest_sha256="0" * 64,
            seams=WorkerValidationSeams(
                environment=_environment(),
                dataset_path_resolver=lambda _: "/installed/populace_us_2024.h5",
                dataset_check=lambda path, _: accessed.append(path),
                calculation_check=lambda _: None,
            ),
        )
    assert accessed == []


def test_us_validation_reports_the_verified_cache_release() -> None:
    resolved = load_stage12_bundle()
    seen: list[str] = []
    cache = {
        "manifest_sha256": "c" * 64,
        "partition_sha256": "d" * 64,
        "years": [2026, 2027, 2025],
        "segment_count": 20,
        "dataset_count": 3,
        "baseline_count": 60,
    }

    result = validate_country_worker(
        country="us",
        expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
        expected_cache_manifest_sha256="c" * 64,
        seams=WorkerValidationSeams(
            environment=_environment(),
            dataset_path_resolver=lambda _: "/installed/populace_us_2024.h5",
            dataset_check=lambda *_: None,
            calculation_check=lambda _: None,
            cache_check=lambda digest, country: seen.append((digest, country)) or cache,
        ),
    )

    assert seen == [("c" * 64, "us")]
    assert result["cache"] == cache


@pytest.mark.parametrize(
    "environment",
    [
        {
            "GOOGLE_APPLICATION_CREDENTIALS_JSON": "{}",
            "STAGE12_DATABASE_URL": "postgresql://runtime:secret@db.example/postgres",
            "V2_RUN_INPUT_BUCKET": "policyengine-stage12-staging",
        },
        {
            "HUGGING_FACE_TOKEN": "test-token",
            "STAGE12_DATABASE_URL": "postgresql://runtime:secret@db.example/postgres",
            "V2_RUN_INPUT_BUCKET": "policyengine-stage12-staging",
        },
        {
            "HUGGING_FACE_TOKEN": "test-token",
            "GOOGLE_APPLICATION_CREDENTIALS_JSON": "{}",
            "V2_RUN_INPUT_BUCKET": "policyengine-stage12-staging",
        },
        {
            "HUGGING_FACE_TOKEN": "test-token",
            "GOOGLE_APPLICATION_CREDENTIALS_JSON": "{}",
            "STAGE12_DATABASE_URL": "postgresql://runtime:secret@db.example/postgres",
        },
    ],
)
def test_validation_rejects_missing_secret_values(environment) -> None:
    resolved = load_stage12_bundle()
    with pytest.raises(RuntimeError, match="missing required secret"):
        validate_country_worker(
            country="us",
            expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
            seams=WorkerValidationSeams(
                environment=environment,
                dataset_path_resolver=lambda _: "/installed/populace_us_2024.h5",
                dataset_check=lambda *_: None,
                calculation_check=lambda _: None,
            ),
        )


def test_validation_rejects_missing_installed_dataset() -> None:
    resolved = load_stage12_bundle()
    with pytest.raises(RuntimeError, match="installed certified dataset"):
        validate_country_worker(
            country="us",
            expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
            seams=WorkerValidationSeams(
                environment=_environment(),
                dataset_path_resolver=lambda _: None,
                dataset_check=lambda *_: None,
                calculation_check=lambda _: None,
            ),
        )


def test_dataset_check_verifies_installed_content(tmp_path) -> None:
    from policyengine_simulation_executor.stage12_worker_validation import (
        _check_dataset_access,
    )

    dataset = tmp_path / "dataset.h5"
    dataset.write_bytes(b"certified-data")
    digest = sha256(b"certified-data").hexdigest()

    _check_dataset_access(str(dataset), digest)

    with pytest.raises(RuntimeError, match="digest differs"):
        _check_dataset_access(str(dataset), "0" * 64)


def _uk_household_hdf(tmp_path, columns: dict[str, list]) -> str:
    import pandas as pd

    dataset = tmp_path / "uk-dataset.h5"
    pd.DataFrame({"household_id": [1, 2], **columns}).to_hdf(
        dataset, key="household", format="table", data_columns=True
    )
    return str(dataset)


@pytest.mark.parametrize("routed", [False, True])
def test_uk_dataset_check_validates_codes_whenever_present(
    monkeypatch, tmp_path, *, routed: bool
) -> None:
    from policyengine_simulation_executor.stage12_worker_validation import (
        _check_uk_local_authority_dataset,
    )

    monkeypatch.setattr(
        "policyengine_simulation_executor.uk_local_authority_metadata."
        "uk_area_regions_routed",
        lambda: routed,
    )

    _check_uk_local_authority_dataset(
        _uk_household_hdf(tmp_path, {"la_code_oa": ["E06000001", "E06000063"]})
    )
    with pytest.raises(ValueError, match="unsupported local-authority code"):
        _check_uk_local_authority_dataset(
            _uk_household_hdf(tmp_path, {"la_code_oa": ["E06000001", "E06000999"]})
        )


def test_uk_dataset_check_admits_missing_codes_only_when_area_regions_are_routed(
    monkeypatch, tmp_path
) -> None:
    from policyengine_simulation_executor.stage12_worker_validation import (
        _check_uk_local_authority_dataset,
    )

    national = _uk_household_hdf(tmp_path, {"region": ["LONDON", "WALES"]})
    routed = {"value": False}
    monkeypatch.setattr(
        "policyengine_simulation_executor.uk_local_authority_metadata."
        "uk_area_regions_routed",
        lambda: routed["value"],
    )

    with pytest.raises(ValueError, match="contains no la_code_oa column"):
        _check_uk_local_authority_dataset(national)

    routed["value"] = True
    _check_uk_local_authority_dataset(national)


def _validate(country="us", expected_digest=None, **seams):
    seams.setdefault("environment", _environment())
    seams.setdefault("dataset_path_resolver", lambda _: f"/installed/{country}.h5")
    seams.setdefault("dataset_check", lambda *_: None)
    seams.setdefault("calculation_check", lambda _: None)
    return validate_country_worker(
        country=country,
        expected_bundle_manifest_sha256=(
            expected_digest or load_stage12_bundle().bundle_manifest_sha256
        ),
        seams=WorkerValidationSeams(**seams),
    )


@pytest.mark.parametrize("country", ["us", "uk"])
def test_validation_reports_the_complete_installed_bundle(country) -> None:
    resolved = load_stage12_bundle()
    country_bundle = next(
        item for item in resolved.bundle.countries if item.country == country
    )
    events = []

    result = _validate(
        country,
        dataset_check=lambda path, _digest: events.append(("dataset", path)),
        calculation_check=lambda name: events.append(("calculation", name)),
        local_authority_resource_check=lambda path: events.append(("uk", path)),
    )

    assert result == {
        "validated": True,
        "country": country,
        "policyengine_version": resolved.bundle.policyengine_version,
        "country_package_name": country_bundle.country_package_name,
        "country_package_version": country_bundle.country_package_version,
        "dataset_identity": country_bundle.default_dataset,
        "dataset_uri": country_bundle.default_dataset_uri,
        "data_artifact_revision": country_bundle.data_artifact_revision,
        "bundle_manifest_sha256": resolved.bundle_manifest_sha256,
        "cache": None,
    }
    expected_events = [("dataset", f"/installed/{country}.h5")]
    if country == "uk":
        expected_events.append(("uk", f"/installed/{country}.h5"))
    expected_events.append(("calculation", country))
    assert events == expected_events


def test_validation_rejects_a_country_the_bundle_does_not_serve(monkeypatch) -> None:
    from policyengine_simulation_executor import stage12_worker_validation

    resolved = load_stage12_bundle()
    us_only = resolved.model_copy(
        update={
            "bundle": resolved.bundle.model_copy(
                update={
                    "countries": tuple(
                        item
                        for item in resolved.bundle.countries
                        if item.country == "us"
                    )
                }
            )
        }
    )
    monkeypatch.setattr(
        stage12_worker_validation, "load_stage12_bundle", lambda: us_only
    )

    with pytest.raises(RuntimeError) as error:
        _validate("uk")

    assert str(error.value) == "installed PolicyEngine.py bundle does not support 'uk'"
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__ is True


def test_validation_uses_the_process_environment_by_default(monkeypatch) -> None:
    for name, value in _environment().items():
        monkeypatch.setenv(name, value)

    assert _validate(environment=None)["validated"] is True

    monkeypatch.delenv("V2_RUN_INPUT_BUCKET")
    with pytest.raises(
        RuntimeError,
        match=r"^Stage 12 worker is missing required secret values: "
        r"V2_RUN_INPUT_BUCKET$",
    ):
        _validate(environment=None)


def test_validation_needs_no_comparison_database_login() -> None:
    environment = {
        name: value
        for name, value in _environment().items()
        if name != "STAGE12_DATABASE_URL"
    }

    assert _validate(environment=environment)["validated"] is True


def test_validation_requires_the_simulation_output_bucket(monkeypatch) -> None:
    # A report run's worker writes its output file there, so a worker
    # deployed without it would fail every report run.
    for name, value in _environment().items():
        monkeypatch.setenv(name, value)

    assert _validate(environment=None)["validated"] is True

    monkeypatch.delenv("V2_SIMULATION_OUTPUT_BUCKET")
    with pytest.raises(
        RuntimeError,
        match=r"^Stage 12 worker is missing required secret values: "
        r"V2_SIMULATION_OUTPUT_BUCKET$",
    ):
        _validate(environment=None)


def test_validation_does_not_ask_for_the_prebuilt_cache_bucket(monkeypatch) -> None:
    # The worker image holds the prepared files, so no worker reads that
    # bucket while it runs, and the workers' Modal secret doesn't name it.
    for name, value in _environment().items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("V2_PREBUILT_CACHE_BUCKET", raising=False)

    assert _validate(environment=None)["validated"] is True


def test_digest_mismatch_is_checked_before_any_dataset_access() -> None:
    events = []

    with pytest.raises(
        RuntimeError,
        match=(
            r"^installed PolicyEngine\.py bundle digest differs "
            r"from deployment input$"
        ),
    ):
        _validate(
            expected_digest="0" * 64,
            dataset_path_resolver=lambda _: events.append("resolve"),
        )

    assert events == []


def _installed_manifest(*, state_codes=("UT", "WY"), state_baselines=True):
    from policyengine_simulation_executor.stage12_cache.models import CacheManifest
    from policyengine_simulation_executor.stage12_cache.precompute_planning import (
        country_prebuilt,
    )
    from policyengine_simulation_executor.stage12_runtime.partition import (
        US_REGION_GROUPS,
    )

    years = country_prebuilt("us").years

    def entry(kind, year, index):
        return {
            "type": kind,
            "path": f"{kind}s/us/{year}-{index}/{kind}-{year}-{index}.h5",
            "filename": f"{kind}-{year}-{index}.h5",
            "folder": "prebuilt/us/populace_us_2024/all",
            "year": year,
            "identity_digest": f"{kind}-{year}-{index}",
            "content_sha256": "f" * 64,
            "size_bytes": 1,
        }

    artifacts = [entry("dataset", year, 0) for year in years]
    artifacts += [
        entry("baseline", year, index)
        for year in years
        for index in range(len(US_REGION_GROUPS))
    ]
    artifacts += [
        {
            "type": "state_dataset",
            "path": f"state-datasets/us/{year}-{state}/acs_year_{year}.h5",
            "filename": f"acs_year_{year}.h5",
            "folder": f"prebuilt/us/acs/{state}",
            "state_code": state,
            "year": year,
            "identity_digest": f"state-{year}-{state}",
            "content_sha256": "f" * 64,
            "size_bytes": 1,
        }
        for year in years
        for state in state_codes
    ]
    if state_baselines:
        artifacts += [
            {
                "type": "state_baseline",
                "path": f"baselines/us/{year}-{state}/baseline-1-{year}-{state}.h5",
                "filename": f"baseline-1-{year}-{state}.h5",
                "folder": f"prebuilt/us/acs/{state}",
                "state_code": state,
                "region": f"state/{state.lower()}",
                "year": year,
                "identity_digest": f"state-baseline-{year}-{state}",
                "content_sha256": "f" * 64,
                "size_bytes": 1,
            }
            for year in years
            for state in state_codes
        ]
    return CacheManifest.model_validate(
        {
            "schema": "manifest-1",
            "country": "us",
            "years": list(years),
            "partition_sha256": "d" * 64,
            "bundle": {
                "bundle_manifest_sha256": "b" * 64,
                "policyengine_version": "5.2.0",
                "core_package_version": "3.0.0",
                "country_package_version": "1.0.0",
                "data_package_version": "2.0.0",
                "data_artifact_revision": "revision",
                "default_dataset": "populace_us_2024",
            },
            "artifacts": artifacts,
        }
    )


def _install_state_files(
    data_folder, manifest, kinds=("state_dataset", "state_baseline")
):
    for item in manifest.artifacts:
        if item.type in kinds:
            folder = data_folder / item.folder
            folder.mkdir(parents=True, exist_ok=True)
            (folder / item.filename).write_bytes(b"h5")


def test_installed_cache_accepts_the_expected_state_files(tmp_path) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest()
    _install_state_files(tmp_path, manifest)

    module._require_installed_artifacts(
        manifest, tmp_path, state_dataset_count=6, state_baseline_count=6
    )


def test_installed_cache_refuses_a_state_file_count_the_bundle_does_not_give(
    tmp_path,
) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest(state_codes=("UT",))
    _install_state_files(tmp_path, manifest)

    with pytest.raises(RuntimeError, match="artifact count differs"):
        module._require_installed_artifacts(
            manifest, tmp_path, state_dataset_count=6, state_baseline_count=6
        )


def test_installed_cache_refuses_a_state_baseline_count_the_bundle_does_not_give(
    tmp_path,
) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest(state_baselines=False)
    _install_state_files(tmp_path, manifest)

    with pytest.raises(RuntimeError, match="artifact count differs"):
        module._require_installed_artifacts(
            manifest, tmp_path, state_dataset_count=6, state_baseline_count=6
        )


def test_installed_cache_refuses_a_missing_state_file(tmp_path) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest()

    with pytest.raises(RuntimeError, match="state dataset file is missing"):
        module._require_installed_artifacts(
            manifest, tmp_path, state_dataset_count=6, state_baseline_count=6
        )


def test_installed_cache_refuses_a_missing_state_baseline_file(tmp_path) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest()
    _install_state_files(tmp_path, manifest, kinds=("state_dataset",))

    with pytest.raises(RuntimeError, match="state baseline file is missing"):
        module._require_installed_artifacts(
            manifest, tmp_path, state_dataset_count=6, state_baseline_count=6
        )


def test_expected_state_file_count_follows_the_installed_bundle(monkeypatch) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module
    from policyengine_simulation_executor.stage12_cache import levels_us
    from policyengine_simulation_executor.stage12_cache.precompute_planning import (
        country_prebuilt,
    )

    monkeypatch.setattr(
        levels_us.UsStateHandler,
        "year_file_targets",
        lambda _handler, _year: ("UT", "WY"),
    )

    assert module.expected_state_dataset_count() == 2 * len(
        country_prebuilt("us").years
    )


def test_expected_state_baseline_count_follows_the_installed_bundle(
    monkeypatch,
) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module
    from policyengine_simulation_executor.stage12_cache import cache_levels, levels_us
    from policyengine_simulation_executor.stage12_cache.levels import DatasetLevel
    from policyengine_simulation_executor.stage12_cache.precompute_planning import (
        country_prebuilt,
    )

    monkeypatch.setattr(
        levels_us.UsStateHandler,
        "baseline_targets",
        lambda _handler, _year: ("UT", "WY"),
    )

    assert module.expected_state_baseline_count() == 2 * len(
        country_prebuilt("us").years
    )
    monkeypatch.setattr(
        cache_levels, "CACHE_BASELINE_LEVELS", {"us": (DatasetLevel.STATE_GROUP,)}
    )
    assert module.expected_state_baseline_count() == 0


def test_the_reported_cache_release_still_matches_its_contract_with_state_files(
    tmp_path,
) -> None:
    """State files and state baselines are not counted in the release."""
    from policyengine_simulation_contract.stage12_manifest import Stage12CacheRelease
    from policyengine_simulation_executor import stage12_worker_validation as module

    manifest = _installed_manifest()

    summary = module._cache_release_summary(manifest, "c" * 64)

    release = Stage12CacheRelease.model_validate(summary)
    assert release.dataset_count == 3
    assert release.baseline_count == 60


def test_uk_validation_checks_the_installed_uk_cache() -> None:
    resolved = load_stage12_bundle()
    seen = []
    cache = {
        "manifest_sha256": "d" * 64,
        "years": [2026, 2027, 2028],
        "dataset_count": 6,
        "baseline_count": 6,
    }

    result = outcome_of(
        lambda: validate_country_worker(
            country="uk",
            expected_bundle_manifest_sha256=resolved.bundle_manifest_sha256,
            expected_cache_manifest_sha256="d" * 64,
            seams=WorkerValidationSeams(
                environment=_environment(),
                dataset_path_resolver=lambda _: "/installed/populace_uk_2024.h5",
                dataset_check=lambda *_: None,
                calculation_check=lambda _: None,
                local_authority_resource_check=lambda _: None,
                cache_check=lambda digest, country: (
                    seen.append((digest, country)) or cache
                ),
            ),
        )
    )

    assert seen == [("d" * 64, "uk")], result
    assert result["cache"] == cache


def _installed_uk_cache(data_folder) -> str:
    """Install a UK cache manifest and its files; return the manifest's digest."""
    artifacts = []
    for kind in ("dataset", "baseline"):
        for year in (2026, 2027, 2028):
            for folder in (uk_inputs.NATIONAL_FOLDER, uk_inputs.DENSE_FOLDER):
                filename = f"{kind}-{year}-{folder.split('/')[2]}.h5"
                (data_folder / folder).mkdir(parents=True, exist_ok=True)
                (data_folder / folder / filename).write_bytes(b"h5")
                artifacts.append(
                    {
                        "type": kind,
                        "path": f"{kind}s/uk/{year}/{filename}",
                        "filename": filename,
                        "folder": folder,
                        "year": year,
                        "identity_digest": f"{kind}-{year}-{folder}",
                        "content_sha256": sha256(b"h5").hexdigest(),
                        "size_bytes": 2,
                    }
                )
    manifest = {
        "schema": "manifest-1",
        "country": "uk",
        "years": [2026, 2027, 2028],
        "partition_sha256": "d" * 64,
        "bundle": {
            "bundle_manifest_sha256": "b" * 64,
            "policyengine_version": "5.2.0",
            "core_package_version": "3.0.0",
            "country_package_version": "1.0.0",
            "data_package_version": "2.0.0",
            "data_artifact_revision": "revision",
            "default_dataset": uk_inputs.DEFAULT_DATASET,
        },
        "artifacts": artifacts,
    }
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    (data_folder / ".prebuilt-cache-manifest.json").write_bytes(payload)
    return sha256(payload).hexdigest()


def test_the_uk_cache_probes_must_load_the_uk_wide_baselines(
    monkeypatch, tmp_path
) -> None:
    from policyengine_simulation_executor import stage12_worker_validation as module

    install_v2_cache_uk_inputs(monkeypatch)
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
    digest = _installed_uk_cache(tmp_path)
    checked_files = []
    calculated = []
    outcomes = {uk_inputs.DEFAULT_DATASET: "hit", uk_inputs.DENSE_DATASET: "hit"}

    def calculate(simulation, **_options):
        calculated.append(simulation)
        return SimpleNamespace(
            cache_outcome=outcomes[simulation.bundle.dataset.identity]
        )

    monkeypatch.setattr(
        module,
        "_check_dataset_access",
        lambda path, _digest: checked_files.append(path),
    )
    monkeypatch.setattr(module, "calculate_simulation_frames", calculate)

    summary = outcome_of(lambda: module._check_installed_cache(digest, "uk"))

    assert checked_files == [
        str(tmp_path / uk_inputs.NATIONAL_FOLDER / "baseline-2026-populace_uk_2024.h5"),
        str(
            tmp_path
            / uk_inputs.DENSE_FOLDER
            / "baseline-2026-populace_uk_2024_dense.h5"
        ),
    ], summary
    assert [
        (
            simulation.year,
            simulation.geography.region,
            simulation.bundle.dataset.identity,
            "region_group" in simulation.options,
            simulation.policy,
        )
        for simulation in calculated
    ] == [
        (2026, "uk", uk_inputs.DEFAULT_DATASET, False, {}),
        (2026, "uk", uk_inputs.DENSE_DATASET, False, {}),
    ]
    assert summary == {
        "manifest_sha256": digest,
        "years": [2026, 2027, 2028],
        "dataset_count": 6,
        "baseline_count": 6,
    }

    outcomes[uk_inputs.DENSE_DATASET] = "miss"
    with pytest.raises(RuntimeError, match="did not load a cache hit"):
        module._check_installed_cache(digest, "uk")
