"""Helpers for using policyengine.py bundle metadata.

The simulation API deploys separate versioned worker apps. The package and data
artifact versions come from the policyengine.py bundle manifest, and worker
images may also include the certified dataset files installed from that bundle.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from policyengine_simulation_contract.dataset_uri import (
    runtime_dataset_uri,
    select_dataset_revision,
    split_dataset_revision,
)

if TYPE_CHECKING:
    from policyengine.provenance.manifest import (
        CountryReleaseManifest,
        DataPackageVersion,
    )

os.environ.setdefault("POLICYENGINE_SKIP_COUNTRY_IMPORTS", "1")

SUPPORTED_COUNTRIES = frozenset({"us", "uk"})
BUNDLE_RECEIPT_FILENAME = ".policyengine-bundle-receipt.json"


@dataclass(frozen=True)
class CountryReleaseBundle:
    """Package versions and dataset locations one country's installed bundle pins.

    ``dataset_uris`` maps dataset names to versioned URIs and
    ``dataset_repo_types`` maps them to their Hugging Face repository type
    (``"model"`` or ``"dataset"``).
    """

    country: str
    policyengine_version: str
    model_package_name: str
    model_version: str
    data_package_name: str
    data_package_version: str
    data_version: str
    data_artifact_revision: str
    default_dataset: str
    default_dataset_uri: str
    dataset_uris: Mapping[str, str]
    dataset_repo_types: Mapping[str, str]
    default_dataset_sha256: str | None = None


_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")


def _sha256_or_none(value: object) -> str | None:
    """Return a SHA-256 as 64 lowercase hex digits, or ``None`` when malformed.

    Only hexadecimal digits count: ``int(value, 16)`` would also accept a
    sign, underscores or surrounding whitespace.
    """
    if isinstance(value, str) and _SHA256_HEX.fullmatch(value):
        return value.lower()
    return None


def _default_dataset_sha256(
    *,
    default_dataset: str,
    data_release: Mapping,
    manifest: CountryReleaseManifest,
) -> str | None:
    """Return the certified SHA-256 of the default dataset, from the bundle.

    The certified data artifact's hash counts only when that artifact is the
    default dataset; otherwise the default dataset's own artifact pin is used.
    """
    certified = _mapping(data_release.get("certified_data_artifact"))
    if certified.get("dataset") == default_dataset:
        digest = _sha256_or_none(certified.get("sha256"))
        if digest is not None:
            return digest
    reference = _mapping(_mapping(data_release.get("datasets")).get(default_dataset))
    digest = _sha256_or_none(reference.get("sha256"))
    if digest is not None:
        return digest
    manifest_certified = getattr(manifest, "certified_data_artifact", None)
    if (
        manifest_certified is not None
        and getattr(manifest_certified, "dataset", None) == default_dataset
    ):
        digest = _sha256_or_none(getattr(manifest_certified, "sha256", None))
        if digest is not None:
            return digest
    manifest_reference = getattr(manifest, "datasets", {}).get(default_dataset)
    return _sha256_or_none(_reference_value(manifest_reference, "sha256"))


def _normalise_country(country: str) -> str:
    country = country.lower()
    if country not in SUPPORTED_COUNTRIES:
        msg = f"Unsupported country: {country}"
        raise ValueError(msg)
    return country


def _artifact_revision(data_package: DataPackageVersion) -> str:
    return data_package.release_manifest_revision or data_package.version


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _reference_value(reference: object, key: str) -> object:
    if isinstance(reference, Mapping):
        return reference.get(key)
    return getattr(reference, key, None)


def _revision_from_uri(uri: str | None) -> str | None:
    if not uri or "@" not in uri:
        return None
    _, revision = split_dataset_revision(uri)
    return revision


def _with_hf_revision_unvalidated(dataset_uri: str, revision: str) -> str:
    if not dataset_uri.startswith("hf://"):
        return dataset_uri
    without_revision = dataset_uri.rsplit("@", maxsplit=1)[0]
    return f"{without_revision}@{revision}"


def _artifact_hf_uri(
    *,
    data_package: DataPackageVersion,
    reference: object,
) -> tuple[str | None, str | None]:
    from policyengine.provenance.manifest import (
        build_hf_uri,
    )

    path = _reference_value(reference, "path")
    if not isinstance(path, str) or not path:
        return None, None
    repo_id = _reference_value(reference, "repo_id") or data_package.repo_id
    repo_type = _reference_value(reference, "repo_type") or data_package.repo_type
    revision = _reference_value(reference, "revision") or _artifact_revision(
        data_package
    )
    return (
        build_hf_uri(
            repo_id=str(repo_id),
            path_in_repo=path,
            revision=str(revision),
        ),
        str(repo_type),
    )


def _dataset_uris_from_manifest(
    manifest: CountryReleaseManifest,
) -> tuple[dict[str, str], dict[str, str]]:
    dataset_uris: dict[str, str] = {}
    dataset_repo_types: dict[str, str] = {}
    for name, reference in manifest.datasets.items():
        uri, repo_type = _artifact_hf_uri(
            data_package=manifest.data_package,
            reference=reference,
        )
        if uri is None:
            continue
        dataset_uris[name] = uri
        if repo_type is not None:
            dataset_repo_types[name] = repo_type
    return dataset_uris, dataset_repo_types


def _dataset_uris_from_release(
    *,
    data_release: Mapping,
    fallback_data_package: DataPackageVersion,
) -> tuple[dict[str, str], dict[str, str]]:
    from policyengine.provenance.manifest import (
        build_hf_uri,
    )

    data_package = _mapping(data_release.get("data_package"))
    datasets = _mapping(data_release.get("datasets"))
    dataset_uris: dict[str, str] = {}
    dataset_repo_types: dict[str, str] = {}
    for name, reference in datasets.items():
        if not isinstance(reference, Mapping):
            continue
        path = reference.get("path")
        if not isinstance(path, str) or not path:
            continue
        repo_id = (
            reference.get("repo_id")
            or data_package.get("repo_id")
            or fallback_data_package.repo_id
        )
        revision = (
            reference.get("revision")
            or data_package.get("release_manifest_revision")
            or data_package.get("version")
            or _artifact_revision(fallback_data_package)
        )
        repo_type = (
            reference.get("repo_type")
            or data_package.get("repo_type")
            or fallback_data_package.repo_type
        )
        dataset_uris[str(name)] = build_hf_uri(
            repo_id=str(repo_id),
            path_in_repo=path,
            revision=str(revision),
        )
        dataset_repo_types[str(name)] = str(repo_type)
    return dataset_uris, dataset_repo_types


def _current_policyengine_bundle() -> Mapping | None:
    try:
        from policyengine.bundle import (
            get_current_bundle,
        )

        return get_current_bundle()
    except Exception:  # noqa: BLE001  # preserve the fallback for invalid legacy bundles
        return None


def _bundle_country_metadata(
    country: str,
) -> tuple[Mapping, Mapping, Mapping, Mapping] | None:
    bundle = _current_policyengine_bundle()
    if not isinstance(bundle, Mapping):
        return None
    country_metadata = bundle.get("countries", {}).get(country)
    if not isinstance(country_metadata, Mapping):
        return None
    packages = bundle.get("packages", {})
    model_package = packages.get(country_metadata.get("model_package"))
    data_releases = bundle.get("data_releases", {})
    data_release = (
        data_releases.get(country, {}) if isinstance(data_releases, Mapping) else {}
    )
    data_package = _mapping(data_release).get("data_package", {})
    if not isinstance(model_package, Mapping):
        return None
    if not isinstance(data_package, Mapping):
        data_package = {}
    if not isinstance(data_release, Mapping):
        data_release = {}
    return bundle, model_package, data_package, data_release


def get_bundled_package_version(package: str) -> str:
    """Return a runtime package version from policyengine.py's bundle manifest."""
    bundle = _current_policyengine_bundle()
    if not isinstance(bundle, Mapping):
        msg = "PolicyEngine.py bundle metadata is unavailable"
        raise TypeError(msg)

    packages = bundle.get("packages")
    if not isinstance(packages, Mapping):
        msg = "PolicyEngine.py bundle has no package mapping"
        raise TypeError(msg)

    package_metadata = packages.get(package)
    if not isinstance(package_metadata, Mapping):
        msg = f"PolicyEngine.py bundle has no metadata for package {package!r}"
        raise TypeError(msg)

    version = package_metadata.get("version")
    if not isinstance(version, str) or not version.strip():
        msg = f"PolicyEngine.py bundle has no version for package {package!r}"
        raise ValueError(msg)
    return version.strip()


def _derive_data_package_version(
    *,
    bundled_data_package: Mapping,
    manifest_data_package_version: str,
) -> str:
    """Return the data package version certified by policyengine.py."""
    version = bundled_data_package.get("version") or manifest_data_package_version
    if not isinstance(version, str) or not version.strip():
        msg = "PolicyEngine.py bundle has no data package version"
        raise ValueError(msg)
    return version.strip()


@lru_cache
def get_country_release_bundle(country: str) -> CountryReleaseBundle:
    """Return package and dataset versions from policyengine.py metadata."""
    country = _normalise_country(country)
    from policyengine.provenance.manifest import (
        get_release_manifest,
    )

    manifest = get_release_manifest(country)
    bundle_metadata = _bundle_country_metadata(country)
    policyengine_version = manifest.policyengine_version
    model_package_name = manifest.model_package.name
    model_version = manifest.model_package.version
    data_package_name = manifest.data_package.name
    data_version = manifest.data_package.version
    data_artifact_revision = _artifact_revision(manifest.data_package)
    default_dataset = manifest.default_dataset
    default_dataset_uri = manifest.default_dataset_uri
    dataset_uris, dataset_repo_types = _dataset_uris_from_manifest(manifest)
    data_package: Mapping = {}
    data_release: Mapping = {}
    if bundle_metadata is not None:
        bundle_manifest, model_package, data_package, data_release = bundle_metadata
        policyengine_version = (
            bundle_manifest.get("policyengine_version") or policyengine_version
        )
        model_package_name = model_package.get("name") or model_package_name
        model_version = model_package.get("version") or model_version
        certified_artifact = _mapping(data_release.get("certified_data_artifact"))
        data_package_name = data_package.get("name") or data_package_name
        data_version = (
            data_release.get("version") or data_package.get("version") or data_version
        )
        default_dataset = (
            data_release.get("default_dataset")
            or certified_artifact.get("dataset")
            or default_dataset
        )
        default_dataset_uri = (
            data_release.get("default_dataset_uri")
            or certified_artifact.get("uri")
            or default_dataset_uri
        )
        data_artifact_revision = (
            data_release.get("data_artifact_revision")
            or data_release.get("artifact_revision")
            or _revision_from_uri(default_dataset_uri)
            or data_release.get("build_id")
            or data_version
        )
        release_dataset_uris, release_dataset_repo_types = _dataset_uris_from_release(
            data_release=data_release,
            fallback_data_package=manifest.data_package,
        )
        dataset_uris.update(release_dataset_uris)
        dataset_repo_types.update(release_dataset_repo_types)
    data_package_version = _derive_data_package_version(
        bundled_data_package=data_package,
        manifest_data_package_version=manifest.data_package.version,
    )
    if default_dataset and default_dataset_uri:
        dataset_uris.setdefault(default_dataset, default_dataset_uri)
        release_data_package = _mapping(data_release).get("data_package")
        release_data_package = _mapping(release_data_package)
        dataset_repo_types.setdefault(
            default_dataset,
            (
                str(release_data_package.get("repo_type", "model"))
                if bundle_metadata is not None
                else manifest.data_package.repo_type
            ),
        )

    default_dataset_sha256 = _default_dataset_sha256(
        default_dataset=str(default_dataset),
        data_release=_mapping(data_release),
        manifest=manifest,
    )

    return CountryReleaseBundle(
        country=country,
        policyengine_version=str(policyengine_version),
        model_package_name=str(model_package_name),
        model_version=str(model_version),
        data_package_name=str(data_package_name),
        data_package_version=str(data_package_version),
        data_version=str(data_version),
        data_artifact_revision=str(data_artifact_revision),
        default_dataset=str(default_dataset),
        default_dataset_uri=str(default_dataset_uri),
        dataset_uris=dataset_uris,
        dataset_repo_types=dataset_repo_types,
        default_dataset_sha256=default_dataset_sha256,
    )


def get_bundled_country_model_version(country: str) -> str:
    """Return the country model package version the installed bundle pins."""
    return get_country_release_bundle(country).model_version


@dataclass(frozen=True)
class RegionDataset:
    """The certified dataset one type of region loads, with that dataset's pins.

    ``revision`` and ``sha256`` are the dataset's own, as the release manifest
    records them, or None when it records none (or a malformed digest). A US
    state or district run reports ``revision`` as its data version
    (``simulation_runtime._selected_dataset_revision`` reads the same entry).
    """

    dataset: str
    revision: str | None
    sha256: str | None


def get_region_datasets(country: str) -> dict[str, RegionDataset]:
    """Return the certified dataset each type of region loads, by region type.

    A region type's ``path_template`` in the release manifest's
    ``region_datasets`` names the dataset with that path, as policyengine.py
    resolves a region's dataset. When datasets share a path, the default
    dataset owns it, else the first name in sorted order, as the Stage 12
    bundle parser decides. A template with placeholders names one file per
    region rather than one dataset, and a template that matches no certified
    dataset names none, so their region types are left out. A manifest
    without region datasets gives an empty dict.
    """
    country = _normalise_country(country)
    from policyengine.provenance.manifest import (
        get_release_manifest,
    )

    manifest = get_release_manifest(country)
    datasets = _mapping(getattr(manifest, "datasets", None))
    default_dataset = get_country_release_bundle(country).default_dataset
    owner_by_path: dict[str, str] = {}
    for name in sorted(datasets):
        path = _reference_value(datasets[name], "path")
        if isinstance(path, str) and (
            name == default_dataset or path not in owner_by_path
        ):
            owner_by_path[path] = str(name)
    region_datasets: dict[str, RegionDataset] = {}
    templates = _mapping(getattr(manifest, "region_datasets", None))
    for region_type, template in templates.items():
        path_template = _reference_value(template, "path_template")
        if not isinstance(path_template, str) or "{" in path_template:
            continue
        name = owner_by_path.get(path_template)
        if name is None:
            continue
        reference = datasets[name]
        revision = _reference_value(reference, "revision")
        region_datasets[str(region_type)] = RegionDataset(
            dataset=name,
            revision=revision if isinstance(revision, str) and revision else None,
            sha256=_sha256_or_none(_reference_value(reference, "sha256")),
        )
    return region_datasets


def _split_requested_revision(requested_data: str) -> tuple[str, str | None]:
    if "@" not in requested_data:
        return requested_data, None
    dataset_name, revision = requested_data.rsplit("@", maxsplit=1)
    if not dataset_name or not revision:
        msg = f"Invalid dataset revision reference: {requested_data}"
        raise ValueError(msg)
    return dataset_name, revision


def resolve_bundle_dataset_name(country: str, requested_data: str | None) -> str:
    """Resolve a requested dataset to a bundle dataset name or a full URI.

    None selects the bundle's default dataset and a full URI passes through.
    ``name@revision`` becomes the bundle URI for ``name`` re-pinned to that
    Hugging Face revision without checking the revision exists; it raises
    ``ValueError`` when the bundle has no dataset called ``name``.
    """
    bundle = get_country_release_bundle(country)
    if requested_data is None:
        return bundle.default_dataset

    if "://" in requested_data:
        return requested_data

    requested_without_revision, revision = _split_requested_revision(requested_data)
    if revision is not None:
        uri = bundle.dataset_uris.get(requested_without_revision)
        if uri is None:
            msg = (
                "Unknown dataset revision reference "
                f"{requested_data!r} for country {bundle.country!r}"
            )
            raise ValueError(msg)
        return _with_hf_revision_unvalidated(uri, revision)
    return requested_without_revision


def resolve_bundle_dataset_uri(country: str, requested_data: str | None) -> str:
    """Return the URI for a requested dataset; names the bundle lacks pass through."""
    bundle = get_country_release_bundle(country)
    dataset_name = resolve_bundle_dataset_name(country, requested_data)
    if "://" in dataset_name:
        return dataset_name
    return bundle.dataset_uris.get(dataset_name, dataset_name)


def _receipt_path() -> Path:
    explicit = os.environ.get("POLICYENGINE_BUNDLE_RECEIPT")
    if explicit:
        return Path(explicit)
    data_folder = os.environ.get("POLICYENGINE_DATA_FOLDER", "/tmp/policyengine-data")  # noqa: S108  # fixed data directory inside the Modal container
    return Path(data_folder) / BUNDLE_RECEIPT_FILENAME


def get_installed_bundle_receipt() -> Mapping | None:
    """Return the image's bundle receipt, or None when it is absent or unreadable.

    The receipt is read from ``POLICYENGINE_BUNDLE_RECEIPT`` if set, else from
    the data folder, on every call.
    """
    path = _receipt_path()
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _receipt_dataset(country: str) -> Mapping | None:
    receipt = get_installed_bundle_receipt()
    if not isinstance(receipt, Mapping):
        return None
    for dataset in receipt.get("datasets", []):
        if isinstance(dataset, Mapping) and dataset.get("country") == country:
            return dataset
    return None


def _is_default_bundle_dataset(
    country: str,
    requested_data: str | None,
    requested_data_version: str | None,
) -> bool:
    bundle = get_country_release_bundle(country)
    if requested_data is None:
        return requested_data_version in {None, bundle.data_version}
    if "://" in requested_data:
        return False
    requested_without_revision, requested_revision = split_dataset_revision(
        requested_data
    )
    revision = select_dataset_revision(
        requested_revision=requested_revision,
        requested_data_version=requested_data_version,
    )
    return requested_without_revision == bundle.default_dataset and revision in {
        None,
        bundle.data_version,
    }


def resolve_local_bundle_dataset_path(
    country: str,
    requested_data: str | None,
    requested_data_version: str | None = None,
) -> str | None:
    """Return a local certified dataset path when the request uses the default."""
    country = _normalise_country(country)
    if not _is_default_bundle_dataset(country, requested_data, requested_data_version):
        return None
    bundle = get_country_release_bundle(country)
    dataset = _receipt_dataset(country)
    if not isinstance(dataset, Mapping):
        return None
    if dataset.get("version") != bundle.data_version:
        return None
    path = dataset.get("path")
    if not isinstance(path, str):
        return None
    if not Path(path).exists():
        return None
    return path


def resolve_runtime_bundle_dataset_uri(
    country: str,
    requested_data: str | None,
    requested_data_version: str | None = None,
    *,
    prefer_local: bool = True,
) -> str:
    """Resolve a request dataset to the reference the worker should load."""
    if prefer_local:
        local_path = resolve_local_bundle_dataset_path(
            country,
            requested_data,
            requested_data_version,
        )
        if local_path is not None:
            return local_path

    bundle = get_country_release_bundle(country)
    if requested_data is None:
        return runtime_dataset_uri(
            bundle.default_dataset_uri,
            default_revision=bundle.data_package_version,
            override_revision=requested_data_version,
            artifact_revision=bundle.data_artifact_revision,
            validate_hf=False,
        )

    requested_without_revision, requested_revision = split_dataset_revision(
        requested_data
    )
    revision = select_dataset_revision(
        requested_revision=requested_revision,
        requested_data_version=requested_data_version,
    )

    if "://" in requested_without_revision:
        override_revision = revision if requested_data_version is not None else None
        runtime_input = (
            requested_data
            if requested_revision is not None and requested_data_version is None
            else requested_without_revision
        )
        return runtime_dataset_uri(
            runtime_input,
            default_revision=(
                bundle.data_package_version
                if requested_without_revision.startswith("hf://")
                else None
            ),
            override_revision=override_revision,
            artifact_revision=bundle.data_artifact_revision,
            validate_hf=False,
        )

    dataset_uri = resolve_bundle_dataset_uri(country, requested_without_revision)
    if dataset_uri == requested_without_revision:
        if revision is not None:
            msg = (
                "Unknown dataset revision reference "
                f"{requested_data!r} for country {bundle.country!r}"
            )
            raise ValueError(msg)
        return requested_data

    return runtime_dataset_uri(
        dataset_uri,
        default_revision=bundle.data_package_version,
        override_revision=revision,
        artifact_revision=bundle.data_artifact_revision,
        validate_hf=False,
    )
