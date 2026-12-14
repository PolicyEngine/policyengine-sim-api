"""Deleting inline household jobs of replaced versions after a deploy."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from policyengine_simulation_contract.stage12_bundle import (
    Stage12BundleManifest,
    Stage12CountryBundle,
    Stage12Dataset,
)
from policyengine_simulation_contract.stage12_manifest import (
    V2CountryWorker,
    V2WorkerValidation,
    V2WorkerVersion,
    add_v2_worker,
    move_v2_default,
    read_v2_manifest,
    v2_application_name,
    write_v2_manifest,
)
from policyengine_simulation_executor.stage12_runtime.inline_household_jobs import (
    delete_inline_household_jobs_of_replaced_versions,
    deployed_household_versions,
)
from policyengine_stage12_persistence import DeployedHouseholdVersions

CORE_PACKAGE_VERSION = "3.33.3"
BUNDLE_MANIFEST_SHA256 = "b" * 64
COUNTRY_PACKAGE_VERSIONS = {
    "6.10.0": {"us": "2.0.0", "uk": "2.172.0"},
    "6.11.0": {"us": "2.1.0", "uk": "2.173.0"},
    "6.12.0": {"us": "2.2.1", "uk": "2.174.1"},
}


def _country_bundle(country: str, package_version: str) -> Stage12CountryBundle:
    package = f"policyengine-{country}"
    dataset = f"populace_{country}_2024"
    revision = f"{dataset}-revision"
    return Stage12CountryBundle(
        country=country,
        country_package_name=package,
        country_package_version=package_version,
        country_package_requirement=f"{package}=={package_version}",
        data_package_name="populace-data",
        data_package_version="0.1.0",
        data_release_version=revision,
        data_artifact_revision=revision,
        default_dataset=dataset,
        default_dataset_uri=f"hf://policyengine/data/{dataset}.h5@{revision}",
        datasets=(
            Stage12Dataset(
                identity=dataset,
                uri=f"hf://policyengine/data/{dataset}.h5@{revision}",
                artifact_revision=revision,
                sha256="a" * 64,
                repo_type="dataset",
            ),
        ),
    )


def _worker(
    policyengine_version: str, *, household_countries: tuple[str, ...] = ("us", "uk")
) -> V2WorkerVersion:
    """Return a validated worker; ``household_countries`` have household functions."""
    package_versions = COUNTRY_PACKAGE_VERSIONS[policyengine_version]
    application_name = v2_application_name(policyengine_version)
    return V2WorkerVersion(
        application_name=application_name,
        report_coordinator_callable="coordinate_report",
        countries=tuple(
            V2CountryWorker(
                country=country,
                economy_capable=True,
                single_simulation_callable=f"run_single_simulation_{country}",
                household_callable=(
                    f"calculate_household_{country}"
                    if country in household_countries
                    else None
                ),
            )
            for country in ("us", "uk")
        ),
        bundle=Stage12BundleManifest(
            policyengine_version=policyengine_version,
            policyengine_requirement=f"policyengine=={policyengine_version}",
            core_package_version=CORE_PACKAGE_VERSION,
            core_package_requirement=f"policyengine-core=={CORE_PACKAGE_VERSION}",
            countries=tuple(
                _country_bundle(country, package_versions[country])
                for country in ("us", "uk")
            ),
        ),
        bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
        validation=V2WorkerValidation(
            validated=True,
            application_name=application_name,
            bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
            validated_at=datetime(2026, 11, 10, tzinfo=UTC),
            validation_invocation_id="validation-1",
            country_validation_invocation_ids={
                country: f"validation-{country}" for country in ("us", "uk")
            },
            household_validation_invocation_ids={
                country: f"household-validation-{country}"
                for country in household_countries
            },
        ),
    )


def _manifest_store(*workers: V2WorkerVersion) -> dict[str, object]:
    """Return a manifest store holding ``workers``, the last of them the default.

    The default moves to it as a deploy moves it once its checks pass.
    """
    manifest = None
    for worker in workers:
        manifest = add_v2_worker(current=manifest, worker=worker)
    store: dict[str, object] = {}
    write_v2_manifest(
        store=store,
        manifest=move_v2_default(
            current=manifest, version=workers[-1].bundle.policyengine_version
        ),
    )
    return store


NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)


class FakeInlineJobStore:
    """Records the versions it keeps and its cutoff; answers how many it deleted."""

    def __init__(self, deleted: int = 0) -> None:
        self.deleted = deleted
        self.kept_versions: list[dict[str, tuple[DeployedHouseholdVersions, ...]]] = []
        self.cutoffs: list[datetime] = []

    def delete_finished_inline_jobs_of_other_versions(
        self, deployed_versions, *, completed_before
    ):
        self.kept_versions.append(dict(deployed_versions))
        self.cutoffs.append(completed_before)
        return self.deleted


def _versions(policyengine_version: str, country: str) -> DeployedHouseholdVersions:
    return DeployedHouseholdVersions(
        country_package_version=COUNTRY_PACKAGE_VERSIONS[policyengine_version][country],
        policyengine_version=policyengine_version,
    )


def test_the_kept_versions_are_the_household_functions_still_called() -> None:
    """Each country's functions in the default worker and the version before it."""
    store = _manifest_store(
        _worker("6.10.0"),
        _worker("6.11.0"),
        _worker("6.12.0", household_countries=("us",)),
    )
    manifest = read_v2_manifest(store)
    assert manifest is not None

    assert deployed_household_versions(manifest) == {
        "us": (_versions("6.12.0", "us"), _versions("6.11.0", "us")),
        "uk": (_versions("6.11.0", "uk"),),
    }


def test_a_deploy_keeps_the_inline_jobs_of_the_version_api_v1_is_on() -> None:
    """API v1 stays on the version before the default until it is upgraded."""
    manifest_store = _manifest_store(
        _worker("6.10.0"), _worker("6.11.0"), _worker("6.12.0")
    )
    job_store = FakeInlineJobStore(deleted=4)

    deleted = delete_inline_household_jobs_of_replaced_versions(
        job_store, manifest_store, now=NOW
    )

    assert deleted == 4
    # A job that finished in the last ten minutes stays, so a caller still
    # polling it, as D3 · 5's helper does for ten minutes, finds it.
    assert job_store.cutoffs == [NOW - timedelta(minutes=10)]
    assert job_store.kept_versions == [
        {
            country: (_versions("6.12.0", country), _versions("6.11.0", country))
            for country in ("us", "uk")
        }
    ]


def test_the_only_version_deployed_keeps_its_inline_jobs_alone() -> None:
    job_store = FakeInlineJobStore()

    delete_inline_household_jobs_of_replaced_versions(
        job_store, _manifest_store(_worker("6.12.0")), now=NOW
    )

    assert job_store.kept_versions == [
        {country: (_versions("6.12.0", country),) for country in ("us", "uk")}
    ]


def test_without_a_given_time_the_cutoff_is_ten_minutes_before_now() -> None:
    """The deploy's function passes no time: the cutoff is UTC, ten minutes ago."""
    job_store = FakeInlineJobStore()
    before = datetime.now(UTC)

    delete_inline_household_jobs_of_replaced_versions(
        job_store, _manifest_store(_worker("6.12.0"))
    )

    after = datetime.now(UTC)
    (cutoff,) = job_store.cutoffs
    assert cutoff.utcoffset() == timedelta(0)
    assert before - timedelta(minutes=10) <= cutoff <= after - timedelta(minutes=10)


def test_without_a_manifest_nothing_is_deleted() -> None:
    """No default to compare with: the deletion fails rather than guess."""
    job_store = FakeInlineJobStore()

    with pytest.raises(LookupError, match="manifest"):
        delete_inline_household_jobs_of_replaced_versions(job_store, {})

    assert job_store.kept_versions == []


def test_a_default_without_household_functions_deletes_nothing() -> None:
    """An unexpected default deletes nothing, whatever the version before it has."""
    job_store = FakeInlineJobStore(deleted=9)

    deleted = delete_inline_household_jobs_of_replaced_versions(
        job_store,
        _manifest_store(_worker("6.11.0"), _worker("6.12.0", household_countries=())),
    )

    assert deleted == 0
    assert job_store.kept_versions == []
