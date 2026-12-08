"""Dataset URI normalization for simulation runtime execution."""

from __future__ import annotations

import re

from policyengine_simulation_contract.hf_dataset import (
    HFDatasetReference,
    is_valid_dataset_revision,
    parse_hf_dataset_uri,
    validate_hf_dataset_uri,
    with_hf_revision,
)
from policyengine_simulation_contract.hf_dataset import (
    with_hf_revision_unvalidated as _with_hf_revision_unvalidated,
)

_POLICYENGINE_DATA_REPO_NAME = re.compile(
    r"policyengine-(?:[a-z0-9]+-)+data(?:-[a-z0-9]+)*"
)


def split_dataset_revision(dataset_uri: str) -> tuple[str, str | None]:
    """Split a trailing ``@revision`` off a dataset URI.

    The revision is None when the URI has no ``@``. Raises ValueError when
    the location is empty or the revision is invalid.
    """
    if "@" not in dataset_uri:
        return dataset_uri, None
    dataset_without_revision, revision = dataset_uri.rsplit("@", maxsplit=1)
    if not dataset_without_revision or not is_valid_dataset_revision(revision):
        msg = f"Invalid dataset revision reference: {dataset_uri}"
        raise ValueError(msg)
    return dataset_without_revision, revision


def _check_dataset_revision(revision: str | None) -> None:
    if revision is not None and not is_valid_dataset_revision(revision):
        msg = f"Invalid dataset revision: {revision!r}"
        raise ValueError(msg)


def select_dataset_revision(
    *,
    requested_revision: str | None,
    requested_data_version: str | None,
) -> str | None:
    """Pick the dataset revision from the URI pin or ``data_version``.

    Either may be given alone; when both are given they must match, otherwise
    ValueError is raised. Supplied revisions must be valid. Returns None when
    neither is set.
    """
    _check_dataset_revision(requested_revision)
    _check_dataset_revision(requested_data_version)
    if (
        requested_revision is not None
        and requested_data_version is not None
        and requested_revision != requested_data_version
    ):
        msg = (
            "Conflicting dataset revisions: "
            f"data requests {requested_revision!r} but data_version is "
            f"{requested_data_version!r}"
        )
        raise ValueError(msg)
    return (
        requested_revision if requested_revision is not None else requested_data_version
    )


def _policyengine_gcs_bucket_for_hf_repo(repo_id: str) -> str | None:
    owner, separator, repo = repo_id.partition("/")
    if owner != "policyengine" or separator != "/":
        return None
    return repo if _POLICYENGINE_DATA_REPO_NAME.fullmatch(repo) else None


def _with_gs_revision(dataset_uri: str, revision: str | None) -> str:
    without_revision, existing_revision = split_dataset_revision(dataset_uri)
    selected_revision = select_dataset_revision(
        requested_revision=existing_revision,
        requested_data_version=revision,
    )
    if selected_revision is None:
        return dataset_uri
    return f"{without_revision}@{selected_revision}"


def _policyengine_data_runtime_uri(
    reference: HFDatasetReference,
    *,
    package_version: str | None,
    override_revision: str | None,
    artifact_revision: str | None,
) -> str | None:
    """Resolve a PolicyEngine data-repository artifact through its GCS mirror."""
    bucket = _policyengine_gcs_bucket_for_hf_repo(reference.repo_id)
    if bucket is None:
        return None

    selected_revision = reference.revision
    if override_revision is not None:
        selected_revision = override_revision
    elif package_version is not None:
        if selected_revision is None or selected_revision == artifact_revision:
            selected_revision = package_version
        elif selected_revision != package_version:
            # A custom HF pin with no corresponding bundle mirror revision
            # stays on HF. Emitting it as GCS would conflict with the default.
            return None

    if selected_revision is not None:
        return f"gs://{bucket}/{reference.path}@{selected_revision}"
    return f"gs://{bucket}/{reference.path}"


def _hf_runtime_uri(
    dataset_uri: str,
    reference: HFDatasetReference,
    *,
    default_revision: str | None,
    override_revision: str | None,
    validate_hf: bool,
) -> str:
    """Resolve the revision of an artifact that remains on Hugging Face."""
    if override_revision is not None:
        if validate_hf:
            return with_hf_revision(dataset_uri, override_revision)
        return _with_hf_revision_unvalidated(dataset_uri, override_revision)
    if default_revision is not None and reference.revision is None:
        if validate_hf:
            return with_hf_revision(dataset_uri, default_revision)
        return _with_hf_revision_unvalidated(dataset_uri, default_revision)
    if not validate_hf:
        return dataset_uri
    return validate_hf_dataset_uri(dataset_uri)


def runtime_dataset_uri(
    dataset_uri: str,
    *,
    default_revision: str | None = None,
    override_revision: str | None = None,
    artifact_revision: str | None = None,
    validate_hf: bool = True,
) -> str:
    """Convert PolicyEngine HF data artifacts to their runtime URI.

    PolicyEngine ``*-data`` and ``*-data-*`` HF repositories use GCS mirrors.
    For HF inputs an override wins, and a default fills a missing pin or
    replaces a mirror pin matching the manifest artifact revision. A custom
    HF pin that differs from the supplied package default stays on HF unless
    it matches the manifest artifact revision. For GCS URIs the override, or
    the default in its absence, must agree with any pin.

    Other HF repositories, including certified Populace bundle datasets,
    remain HF URIs. Trusted bundle callers can disable live HF validation.
    """
    parsed = parse_hf_dataset_uri(dataset_uri)
    if parsed is None and not dataset_uri.startswith("gs://"):
        return dataset_uri
    _check_dataset_revision(default_revision)
    _check_dataset_revision(override_revision)
    if parsed is None:
        return _with_gs_revision(dataset_uri, override_revision or default_revision)

    policyengine_data_uri = _policyengine_data_runtime_uri(
        parsed,
        package_version=default_revision,
        override_revision=override_revision,
        artifact_revision=artifact_revision,
    )
    if policyengine_data_uri is not None:
        return policyengine_data_uri

    return _hf_runtime_uri(
        dataset_uri,
        parsed,
        default_revision=default_revision,
        override_revision=override_revision,
        validate_hf=validate_hf,
    )
