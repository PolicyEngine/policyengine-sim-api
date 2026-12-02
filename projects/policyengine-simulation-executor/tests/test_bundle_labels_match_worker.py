"""The gateway's policyengine_bundle names what the worker loads and reports.

The gateway labels a job from the routing bundle metadata the publisher
records (``region_datasets``), while the worker picks its dataset from
policyengine.py's region registry (``resolve_region`` and
``_resolve_dataset_selection``) and reports a data version of its own. These
tests run both on the installed bundle, with nothing stubbed but the SPM
forecast, so a later .py that routes a region type to another dataset, or
changes one source and not the other, fails here.
"""

from importlib import import_module

import pytest
from policyengine.provenance.manifest import get_release_manifest
from policyengine_simulation_contract.local_area_breakdown import (
    LOCAL_AREAS_BREAKDOWN,
)
from policyengine_simulation_contract.local_area_breakdown import (
    UK_AREA_REGION_TYPES as CONTRACT_UK_AREA_REGION_TYPES,
)
from policyengine_simulation_executor.simulation_output_provenance import (
    output_data_version,
)
from policyengine_simulation_executor.simulation_runtime import (
    _manifest_dataset_revision,
    _resolve_dataset_selection,
    _selected_dataset_revision,
    resolve_region,
)
from policyengine_simulation_executor.uk_local_authority_metadata import (
    UK_AREA_REGION_TYPES,
    routed_uk_area_dataset_name,
)
from policyengine_simulation_gateway.bundle_payloads import build_policyengine_bundle
from policyengine_simulation_gateway.route_resolution import RouteResolution


@pytest.fixture(scope="module")
def published_route() -> RouteResolution:
    """Route to the installed bundle, as the routing publisher records it."""
    from policyengine_simulation_executor import spm as executor_spm
    from src.modal.routing_publisher import bundles as routing_bundles

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(executor_spm, "runtime_spm_capability", lambda: None)
        metadata = routing_bundles.build_bundle_manifest_metadata(
            app_name="policyengine-simulation-installed",
            policyengine_version="installed",
        )
    return RouteResolution(
        app_name=metadata["app_name"],
        response_version="installed",
        policyengine_version=metadata["policyengine_version"],
        bundle_manifest=dict(metadata),
    )


def _country_module(country: str):
    return import_module(f"policyengine.tax_benefit_models.{country}")


def _worker_label(country: str, region: str) -> tuple[str, str]:
    """Return the dataset a worker loads for ``region`` and the version it reports."""
    resolution = resolve_region(
        country_module=_country_module(country),
        country=country,
        params={"region": region},
    )
    selection = _resolve_dataset_selection(
        {"country": country}, region_resolution=resolution
    )
    data_version = output_data_version(
        country,
        runtime=None,
        resolved=_selected_dataset_revision(country, selection),
    )
    return selection.name, data_version


def _label_mismatches(
    country: str,
    route: RouteResolution,
    worker: tuple[str, str],
    *,
    region: str | None = None,
    breakdown: str | None = None,
) -> list[str]:
    """Say how the gateway's bundle differs from the worker's dataset and version.

    ``worker`` is the dataset the worker loads and the data version it reports.
    """
    dataset, data_version = worker
    reference = get_release_manifest(country).datasets[dataset]
    bundle = build_policyengine_bundle(
        country, route, region=region, breakdown=breakdown
    )
    mismatches = []
    if bundle.dataset is None or reference.path not in bundle.dataset:
        mismatches.append(f"dataset {bundle.dataset} is not {dataset}")
    if bundle.dataset_sha256 != reference.sha256:
        mismatches.append(
            f"dataset_sha256 {bundle.dataset_sha256} is not {dataset}'s "
            f"{reference.sha256}"
        )
    if bundle.data_version != data_version:
        mismatches.append(
            f"data_version {bundle.data_version} is not the worker's {data_version}"
        )
    return mismatches


def test_the_contract_names_the_executors_uk_area_region_types():
    # The gateway reads the contract's set; the worker and Stage 12 read the
    # executor's.
    assert frozenset(UK_AREA_REGION_TYPES) == CONTRACT_UK_AREA_REGION_TYPES


@pytest.mark.parametrize(
    ("country", "region"),
    [
        ("us", "us"),
        ("us", "state/KS"),
        ("us", "congressional_district/KS-03"),
        ("uk", "uk"),
        ("uk", "country/wales"),
        ("uk", "constituency/E14001063"),
        ("uk", "local_authority/E09000022"),
    ],
)
def test_the_bundle_names_what_a_regions_run_loads_and_reports(
    published_route: RouteResolution, country: str, region: str
):
    # A UK constituency or local authority loads the local-area dataset but
    # reports the release's data version (#1161); a US state or district
    # reports the ACS-local dataset's revision.
    assert (
        _label_mismatches(
            country, published_route, _worker_label(country, region), region=region
        )
        == []
    )


@pytest.mark.parametrize("region", [None, "uk", "country/wales"])
def test_the_bundle_names_what_a_local_area_breakdown_loads_and_reports(
    published_route: RouteResolution, region: str | None
):
    # The worker's breakdown result reports the local-area dataset's revision
    # (``_run_local_area_breakdown_core``).
    dataset = routed_uk_area_dataset_name()

    assert (
        _label_mismatches(
            "uk",
            published_route,
            (dataset, _manifest_dataset_revision("uk", dataset)),
            region=region,
            breakdown=LOCAL_AREAS_BREAKDOWN,
        )
        == []
    )


@pytest.mark.parametrize("country", ["us", "uk"])
def test_every_installed_region_type_is_labelled_with_what_its_run_loads(
    published_route: RouteResolution, country: str
):
    """Walk one region of each type in the installed region registry."""
    first_of_type: dict[str, str] = {}
    for region in _country_module(country).model.region_registry.regions:
        first_of_type.setdefault(region.region_type, region.code)

    mismatches: dict[str, list[str]] = {}
    for region_type, code in first_of_type.items():
        try:
            worker = _worker_label(country, code)
        except ValueError:
            # The worker refuses the region (a US place, today), so the job
            # fails before any label is shown.
            continue
        found = _label_mismatches(country, published_route, worker, region=code)
        if found:
            mismatches[f"{region_type} ({code})"] = found

    assert mismatches == {}
