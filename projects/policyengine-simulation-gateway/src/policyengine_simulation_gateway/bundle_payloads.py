"""Describe the release bundle a route serves, as responses and jobs report it."""

import re
from dataclasses import dataclass, replace
from typing import Any

from policyengine_simulation_contract.dataset_uri import runtime_dataset_uri
from policyengine_simulation_contract.gateway_models import PolicyEngineBundle
from policyengine_simulation_contract.hf_dataset import HuggingFaceDatasetReferenceError
from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREAS_BREAKDOWN,
    UK_AREA_REGION_TYPES,
)
from policyengine_simulation_contract.spm import SPMCapability, SPMInputError
from policyengine_simulation_contract.stage12_bundle import region_type_of

from policyengine_simulation_gateway.route_resolution import (
    RouteResolution,
    routing_state_bundles,
)
from policyengine_simulation_gateway.routes_common import logger


def _country_bundle_data_version(country_bundle: dict) -> str | None:
    data_version = country_bundle.get("data_version")
    return data_version if isinstance(data_version, str) else None


def _country_bundle_data_package_version(country_bundle: dict) -> str | None:
    package_version = country_bundle.get("data_package_version")
    if isinstance(package_version, str):
        return package_version
    return _country_bundle_data_version(country_bundle)


def _country_bundle_data_artifact_revision(country_bundle: dict) -> str | None:
    artifact_revision = country_bundle.get("data_artifact_revision")
    return artifact_revision if isinstance(artifact_revision, str) else None


def _revision_from_dataset_uri(dataset_uri: str | None) -> str | None:
    if not isinstance(dataset_uri, str) or "@" not in dataset_uri:
        return None
    return dataset_uri.rsplit("@", maxsplit=1)[1]


def _bundle_response_data_version(
    *,
    country_bundle: dict,
    resolved_dataset: str | None,
) -> str | None:
    return _country_bundle_data_version(country_bundle) or _revision_from_dataset_uri(
        resolved_dataset
    )


def _resolve_dataset_uri_from_app_bundle(
    *,
    app_bundle: dict,
    country: str,
) -> str | None:
    country_bundle = app_bundle.get(country.lower())
    if not isinstance(country_bundle, dict):
        return None
    dataset_uri = country_bundle.get("default_dataset_uri")
    if not isinstance(dataset_uri, str):
        return None
    return runtime_dataset_uri(
        dataset_uri,
        default_revision=_country_bundle_data_package_version(country_bundle),
        artifact_revision=_country_bundle_data_artifact_revision(country_bundle),
        validate_hf=False,
    )


_SHA256_HEX = re.compile(r"[0-9a-f]{64}")

# A local-area breakdown runs on the dataset the bundle routes UK area regions
# to. The routing publisher declares the breakdown capability only for a
# bundle that routes constituency and local-authority regions to one dataset,
# so the constituency entry names it.
_LOCAL_AREA_BREAKDOWN_REGION_TYPE = "constituency"


def _sha256_or_none(digest: object) -> str | None:
    """Return ``digest`` when it is 64 lowercase hex digits, else None."""
    # fullmatch: ``$`` would also accept a trailing newline.
    if isinstance(digest, str) and _SHA256_HEX.fullmatch(digest):
        return digest
    return None


def _certified_dataset_sha256(country_bundle: dict) -> str | None:
    """Return the certified SHA-256 of the app's default dataset, if recorded.

    The digest describes the default dataset only, so it is reported only
    beside the default dataset's URI (``_default_dataset_label``); a response
    naming a region's own dataset reports that dataset's digest instead.
    Malformed or missing values are omitted rather than repeated.
    """
    return _sha256_or_none(country_bundle.get("default_dataset_sha256"))


@dataclass(frozen=True)
class _DatasetLabel:
    """The dataset a bundle response names, with its data version and digest."""

    dataset: str | None
    data_version: str | None
    sha256: str | None


def _default_dataset_label(
    *,
    app_bundle: dict,
    country: str,
    country_bundle: dict,
) -> _DatasetLabel:
    """Label the app's default dataset, at the release's data version."""
    resolved_dataset = _resolve_dataset_uri_from_app_bundle(
        app_bundle=app_bundle,
        country=country,
    )
    return _DatasetLabel(
        dataset=resolved_dataset,
        data_version=_bundle_response_data_version(
            country_bundle=country_bundle,
            resolved_dataset=resolved_dataset,
        ),
        sha256=_certified_dataset_sha256(country_bundle),
    )


def _requested_region_type(
    country: str,
    *,
    region: str | None,
    breakdown: str | None,
) -> str | None:
    """Return the type of region whose dataset a request's run loads.

    The region is read as the worker reads it (``region_type_of``): no region,
    or the country itself, is ``national``, and ``state/ca``, ``ca`` and
    ``congressional_district/CA-01`` are ``state``, ``state`` and
    ``congressional_district``. A local-area breakdown runs on the dataset of
    the UK's area regions, whatever its region.
    """
    if breakdown == LOCAL_AREAS_BREAKDOWN:
        return _LOCAL_AREA_BREAKDOWN_REGION_TYPE
    return region_type_of(country.lower(), region)


def _region_dataset_label(
    country_bundle: dict,
    region_type: str | None,
) -> _DatasetLabel | None:
    """Label the dataset ``region_type`` regions load, unless it is the default.

    None when the bundle names no dataset of their own for them: a bundle
    published before region datasets were recorded, a region type without an
    entry (such as a UK nation, which filters the national dataset), an entry
    naming the default dataset (a national run), or one naming a dataset the
    bundle has no URI for. The URI resolves as the default dataset's does,
    and keeps the dataset's own revision. The data version is the revision
    the release records for that dataset, which a US state or district
    run's result and a UK local-area breakdown's result also report, else
    the URI's revision (``build_policyengine_bundle`` replaces it for a
    single UK area region). The digest is that dataset's own: the default
    dataset's never describes it, so a digest the bundle does not record is
    omitted.
    """
    region_datasets = country_bundle.get("region_datasets")
    if region_type is None or not isinstance(region_datasets, dict):
        return None
    entry = region_datasets.get(region_type)
    if not isinstance(entry, dict):
        return None
    name = entry.get("dataset")
    dataset_uris = country_bundle.get("dataset_uris")
    if (
        not isinstance(name, str)
        or name == country_bundle.get("default_dataset")
        or not isinstance(dataset_uris, dict)
    ):
        return None
    dataset_uri = dataset_uris.get(name)
    if not isinstance(dataset_uri, str):
        return None
    resolved_dataset = runtime_dataset_uri(
        dataset_uri,
        default_revision=_country_bundle_data_package_version(country_bundle),
        artifact_revision=_country_bundle_data_artifact_revision(country_bundle),
        validate_hf=False,
    )
    revision = entry.get("revision")
    return _DatasetLabel(
        dataset=resolved_dataset,
        data_version=(
            revision
            if isinstance(revision, str) and revision
            else _revision_from_dataset_uri(resolved_dataset)
        ),
        sha256=_sha256_or_none(entry.get("sha256")),
    )


def _reports_release_data_version(
    country: str,
    *,
    region_type: str | None,
    breakdown: str | None,
) -> bool:
    """Whether a run on a region's own dataset reports the release's data version.

    A single UK constituency or local-authority run loads the local-area
    dataset but reports the release's data version, as the worker's result
    does (``simulation_runtime._selected_dataset_revision`` gives a revision
    only for a US state or district run) and as Stage 12 does
    (``stage12_runtime.aggregation.reported_data_version``, #1161). A UK
    local-area breakdown reports the local-area dataset's revision, as the
    worker's breakdown result does (``_run_local_area_breakdown_core``).
    """
    return (
        country.lower() == "uk"
        and breakdown != LOCAL_AREAS_BREAKDOWN
        and region_type in UK_AREA_REGION_TYPES
    )


def build_policyengine_bundle(
    country: str,
    resolution: RouteResolution,
    *,
    region: str | None = None,
    breakdown: str | None = None,
) -> PolicyEngineBundle:
    """Describe the release bundle ``resolution`` serves for a request.

    ``dataset`` and ``dataset_sha256`` describe the dataset the request's run
    loads. That is the dataset the bundle routes the request's type of region
    to (its ``region_datasets``), such as the US ACS-local dataset for a state
    or congressional district, or the UK local-area dataset for a
    constituency, a local authority or a local-area breakdown. Otherwise, and
    for every bundle published before region datasets were recorded, it is
    the app's default dataset. ``data_version`` is the one the run's result
    reports: that dataset's revision, except for a single UK constituency or
    local authority, which reports the release's data version
    (``_reports_release_data_version``).
    """
    app_bundle = resolution.bundle_manifest
    country_bundle = app_bundle.get(country.lower())
    if not isinstance(country_bundle, dict):
        country_bundle = {}
    region_type = _requested_region_type(country, region=region, breakdown=breakdown)
    default_label = _default_dataset_label(
        app_bundle=app_bundle,
        country=country,
        country_bundle=country_bundle,
    )
    dataset_label = _region_dataset_label(country_bundle, region_type)
    if dataset_label is None:
        dataset_label = default_label
    elif _reports_release_data_version(
        country, region_type=region_type, breakdown=breakdown
    ):
        dataset_label = replace(dataset_label, data_version=default_label.data_version)
    model_version = country_bundle.get("model_version") or resolution.response_version
    policyengine_version = app_bundle.get(
        "policyengine_version", resolution.policyengine_version
    )
    capability = app_bundle.get("spm") if country.lower() == "us" else None
    if capability is not None:
        try:
            capability = SPMCapability.model_validate(capability)
        except ValueError as exc:
            error_code = "SPM_CONFIGURATION_UNAVAILABLE"
            raise SPMInputError(
                error_code,
                "This worker bundle has invalid canonical SPM capability metadata",
            ) from exc
    return PolicyEngineBundle(
        model_version=str(model_version),
        policyengine_version=(
            str(policyengine_version) if isinstance(policyengine_version, str) else None
        ),
        data_version=dataset_label.data_version,
        dataset=dataset_label.dataset,
        dataset_sha256=dataset_label.sha256,
        spm=capability,
    )


def bundle_identities(state: dict) -> dict[str, dict[str, PolicyEngineBundle]]:
    """Each deployed wrapper version's country bundle identity, for ``/versions``.

    Entries without a stated model version are skipped: ``/versions`` reports
    only identities the registry recorded, never a fallback. An entry whose
    dataset cannot be resolved is reported without a dataset rather than
    failing the whole response. An identity names the bundle's default
    dataset: it describes no request, so unlike a job's bundle
    (``build_policyengine_bundle``) it never names a region's own dataset.
    """
    identities: dict[str, dict[str, PolicyEngineBundle]] = {}
    for policyengine_version, app_bundle in routing_state_bundles(state).items():
        if not isinstance(app_bundle, dict):
            continue
        countries: dict[str, PolicyEngineBundle] = {}
        for country in ("us", "uk"):
            country_bundle = app_bundle.get(country)
            if not isinstance(country_bundle, dict):
                continue
            model_version = country_bundle.get("model_version")
            if not isinstance(model_version, str) or not model_version.strip():
                continue
            try:
                resolved_dataset = _resolve_dataset_uri_from_app_bundle(
                    app_bundle=app_bundle, country=country
                )
            except (ValueError, HuggingFaceDatasetReferenceError) as exc:
                # One historical entry with an unresolvable dataset must not
                # take /versions down for every caller; report it without one.
                logger.warning(
                    "Cannot resolve the %s dataset of policyengine %s "
                    "for /versions: %s",
                    country,
                    policyengine_version,
                    exc,
                )
                resolved_dataset = None
            data_version = _bundle_response_data_version(
                country_bundle=country_bundle, resolved_dataset=resolved_dataset
            )
            wrapper_version = app_bundle.get(
                "policyengine_version", policyengine_version
            )
            countries[country] = PolicyEngineBundle(
                model_version=model_version,
                policyengine_version=(
                    str(wrapper_version) if isinstance(wrapper_version, str) else None
                ),
                data_version=str(data_version)
                if isinstance(data_version, str)
                else None,
                dataset=resolved_dataset,
                dataset_sha256=_certified_dataset_sha256(country_bundle),
            )
        if countries:
            identities[str(policyengine_version)] = countries
    return identities


def bundle_payload(
    bundle: PolicyEngineBundle,
    **dump_kwargs: Any,  # noqa: ANN401  # forwarded unchanged to BaseModel.model_dump
) -> dict:
    """Dump a bundle, omitting fields added after the legacy body when unset.

    The 202 and 500 job bodies splat this dict in directly, bypassing the
    routes' ``response_model_exclude_none``. Every other optional bundle
    field was already emitted as an explicit null before canonical SPM, so
    only the newer keys (``spm``, ``dataset_sha256``) are dropped when they
    are unset: a legacy body stays byte-identical.
    """
    exclude = {key for key in ("spm", "dataset_sha256") if getattr(bundle, key) is None}
    return bundle.model_dump(exclude=exclude or None, **dump_kwargs)
