"""Tests for dataset URI normalization."""

import pytest
from policyengine_simulation_contract.dataset_uri import (
    _with_hf_revision_unvalidated,
    runtime_dataset_uri,
    select_dataset_revision,
)


def test_runtime_dataset_uri_preserves_populace_build_revision_when_package_differs(
    monkeypatch,
):
    dataset_uri = (
        "hf://policyengine/populace-uk-private/populace_uk_2023.h5@populace-uk-build"
    )

    def reject_hf_validation(dataset_uri: str, revision: str) -> str:
        msg = (
            "HF validation should not run for trusted bundle data: "
            f"{dataset_uri}@{revision}"
        )
        raise AssertionError(msg)

    monkeypatch.setattr(
        "policyengine_simulation_contract.dataset_uri.with_hf_revision",
        reject_hf_validation,
    )

    assert (
        runtime_dataset_uri(
            dataset_uri,
            default_revision="0.1.0",
            artifact_revision="populace-uk-build",
            validate_hf=False,
        )
        == dataset_uri
    )


def test_runtime_dataset_uri_uses_package_version_for_policyengine_data_repo():
    assert (
        runtime_dataset_uri(
            "hf://policyengine/policyengine-uk-data-private/"
            "enhanced_frs_2024_25.h5@release-manifest-revision",
            default_revision="1.56.16",
            artifact_revision="release-manifest-revision",
            validate_hf=False,
        )
        == "gs://policyengine-uk-data-private/enhanced_frs_2024_25.h5@1.56.16"
    )


def test_runtime_dataset_uri_preserves_explicit_hf_data_version():
    assert (
        runtime_dataset_uri(
            "hf://external/example-data/file.h5@custom-v1",
            default_revision="bundle-default",
            artifact_revision="artifact-revision",
            validate_hf=False,
        )
        == "hf://external/example-data/file.h5@custom-v1"
    )


def test_runtime_dataset_uri_override_revision_wins_for_hf_uri():
    assert (
        runtime_dataset_uri(
            "hf://external/example-data/file.h5@custom-v1",
            default_revision="bundle-default",
            override_revision="custom-v2",
            artifact_revision="artifact-revision",
            validate_hf=False,
        )
        == "hf://external/example-data/file.h5@custom-v2"
    )


def test_runtime_dataset_uri_still_validates_unmanaged_hf_revisions(monkeypatch):
    def pin_hf_revision(dataset_uri: str, revision: str) -> str:
        return f"{dataset_uri.rsplit('@', maxsplit=1)[0]}@{revision}"

    monkeypatch.setattr(
        "policyengine_simulation_contract.dataset_uri.with_hf_revision",
        pin_hf_revision,
    )

    assert (
        runtime_dataset_uri(
            "hf://external/example-data/file.h5@old",
            override_revision="new",
        )
        == "hf://external/example-data/file.h5@new"
    )


def test_runtime_dataset_uri_rejects_conflicting_gcs_revisions():
    with pytest.raises(ValueError, match="Conflicting dataset revisions"):
        runtime_dataset_uri(
            "gs://external-bucket/custom/file.h5@custom-v1",
            default_revision="custom-v2",
        )


@pytest.mark.parametrize("repo", ["policyengine-database", "policyengine-us-datasets"])
def test_runtime_dataset_uri_does_not_mirror_partial_data_repo_names(repo):
    uri = f"hf://policyengine/{repo}/file.h5@release"
    assert runtime_dataset_uri(uri, validate_hf=False) == uri


@pytest.mark.parametrize("artifact_revision", [None, "bundle-artifact"])
def test_runtime_dataset_uri_is_idempotent_with_an_explicit_mirror_pin(
    artifact_revision,
):
    uri = "hf://policyengine/policyengine-uk-data-private/file.h5@custom"
    revisions = {
        "default_revision": "bundle-package",
        "artifact_revision": artifact_revision,
    }

    resolved = runtime_dataset_uri(uri, **revisions, validate_hf=False)
    assert resolved == uri
    assert runtime_dataset_uri(resolved, **revisions, validate_hf=False) == resolved


@pytest.mark.parametrize("versions", [("", None), (None, ""), ("", "")])
def test_select_dataset_revision_rejects_empty_versions(versions):
    pin, data_version = versions
    with pytest.raises(ValueError, match="Invalid dataset revision"):
        select_dataset_revision(
            requested_revision=pin, requested_data_version=data_version
        )


@pytest.mark.parametrize(
    "uri",
    [
        "gs://external-bucket/file.h5",
        "hf://policyengine/policyengine-uk-data-private/file.h5",
        "hf://external/example-data/file.h5",
    ],
)
@pytest.mark.parametrize("revision", ["", " ", "release@other"])
def test_runtime_dataset_uri_rejects_invalid_overrides(uri, revision):
    with pytest.raises(ValueError, match="Invalid dataset revision"):
        runtime_dataset_uri(
            uri,
            default_revision="fallback",
            override_revision=revision,
            validate_hf=False,
        )


def test_runtime_dataset_uri_rejects_an_empty_default_revision():
    with pytest.raises(ValueError, match="Invalid dataset revision"):
        runtime_dataset_uri(
            "gs://external-bucket/file.h5",
            default_revision="",
            validate_hf=False,
        )


def test_runtime_dataset_uri_rejects_whitespace_before_hf_scheme():
    with pytest.raises(ValueError, match="Invalid Hugging Face dataset URI"):
        runtime_dataset_uri(" hf://external/example-data/file.h5", validate_hf=False)


def test_with_hf_revision_unvalidated_rejects_empty_input_pin():
    with pytest.raises(ValueError, match="Invalid Hugging Face dataset URI"):
        _with_hf_revision_unvalidated("hf://org/repo/file.h5@", "replacement")
