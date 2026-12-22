"""Fixed inputs for the tests of the v2 report app's UK cache.

The v2 cache (``prebuilt_cache``) plans, keys and looks up its files from the
installed bundle, the release bundle, .py's dataset names, the UK
country model's regions, the release's routing of UK area regions and its own
cache bucket. ``install_v2_cache_uk_inputs`` replaces each with a fixed
stand-in, so the UK plan, keys and lookups are pure functions of the values
below:

* the installed bundle lists two UK datasets, the default (national)
  ``populace_uk_2024`` and the dense ``populace_uk_2024_dense``, which the
  bundle routes constituency and local-authority regions to, with fixed
  hashes, revisions and package versions, and a fixed bundle digest;
* the release bundle maps the same two names to fixed URIs;
* the release routes UK area regions to the dense dataset;
* the four UK nations are ``country`` row filters on the default dataset;
* .py's dataset-name lookups return the dataset's own name;
* the cache bucket is a fake GCS client kept in memory
  (``fixtures.v2_cache_us_inputs.InMemoryCacheBucket``).

The output plans come from this repository's code and the installed .py, as
they do in production. ``outcome_of`` lets a test assert on what a call
returns or raises, so a test of behaviour a change adds fails on its
assertion, showing today's error, instead of erroring.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING

from policyengine.core.scoping_strategy import RowFilterStrategy
from policyengine_simulation_contract.installed_bundle import (
    BundleDataset,
    BundleManifest,
    BundleRegionDataset,
    CountryBundle,
    ResolvedBundle,
)
from policyengine_simulation_executor import (
    region_resolution,
    release_bundle,
    simulation_runtime,
    uk_local_authority_metadata,
)
from policyengine_simulation_executor.prebuilt_cache import (
    planned_simulations,
    precompute_baselines,
    precompute_datasets,
    precompute_planning,
    store,
)
from policyengine_simulation_executor.run_execution import (
    local_area_datasets,
)
from policyengine_simulation_executor.run_execution import (
    simulation as worker_simulation,
)

from fixtures.v2_cache_us_inputs import InMemoryCacheBucket

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

UK = "uk"
DEFAULT_DATASET = "populace_uk_2024"
DENSE_DATASET = "populace_uk_2024_dense"
DEFAULT_DATASET_URI = "hf://policyengine/populace-uk/populace_uk_2024.h5@rev-default"
DENSE_DATASET_URI = "hf://policyengine/populace-uk/populace_uk_2024_dense.h5@rev-dense"
BUNDLE_MANIFEST_SHA256 = "c" * 64
DEFAULT_DATASET_SHA256 = "3" * 64
DENSE_DATASET_SHA256 = "4" * 64
POLICYENGINE_VERSION = "6.20.0"
CORE_PACKAGE_VERSION = "3.33.3"
UK_PACKAGE_VERSION = "2.80.0"
DATA_PACKAGE_VERSION = "1.2.0"
DATA_ARTIFACT_REVISION = "rev-default"
NATIONAL_FOLDER = f"prebuilt/uk/{DEFAULT_DATASET}/all"
DENSE_FOLDER = f"prebuilt/uk/{DENSE_DATASET}/all"
# The four nations, as the UK model's ``country`` row filters name them.
UK_NATIONS: tuple[tuple[str, str], ...] = (
    ("country/england", "ENGLAND"),
    ("country/scotland", "SCOTLAND"),
    ("country/wales", "WALES"),
    ("country/northern_ireland", "NORTHERN_IRELAND"),
)


def fixed_uk_installed_bundle() -> ResolvedBundle:
    """Return the installed bundle with the two UK datasets, fixed values."""
    default = BundleDataset(
        identity=DEFAULT_DATASET,
        uri=DEFAULT_DATASET_URI,
        artifact_revision=DATA_ARTIFACT_REVISION,
        sha256=DEFAULT_DATASET_SHA256,
        repo_type="dataset",
    )
    dense = BundleDataset(
        identity=DENSE_DATASET,
        uri=DENSE_DATASET_URI,
        artifact_revision="rev-dense",
        sha256=DENSE_DATASET_SHA256,
        repo_type="dataset",
    )
    country = CountryBundle(
        country=UK,
        country_package_name="policyengine-uk",
        country_package_version=UK_PACKAGE_VERSION,
        country_package_requirement=f"policyengine-uk=={UK_PACKAGE_VERSION}",
        data_package_name="populace-uk",
        data_package_version=DATA_PACKAGE_VERSION,
        data_release_version=DATA_PACKAGE_VERSION,
        data_artifact_revision=DATA_ARTIFACT_REVISION,
        default_dataset=DEFAULT_DATASET,
        default_dataset_uri=DEFAULT_DATASET_URI,
        datasets=(default, dense),
        region_datasets=(
            BundleRegionDataset(region_type="constituency", dataset=DENSE_DATASET),
            BundleRegionDataset(region_type="local_authority", dataset=DENSE_DATASET),
        ),
    )
    return ResolvedBundle(
        bundle=BundleManifest(
            policyengine_version=POLICYENGINE_VERSION,
            policyengine_requirement=f"policyengine=={POLICYENGINE_VERSION}",
            core_package_version=CORE_PACKAGE_VERSION,
            core_package_requirement=f"policyengine-core=={CORE_PACKAGE_VERSION}",
            countries=(country,),
        ),
        bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
    )


def fixed_uk_release_bundle() -> SimpleNamespace:
    """Return the UK release bundle region and dataset resolution read."""
    return SimpleNamespace(
        country=UK,
        policyengine_version=POLICYENGINE_VERSION,
        model_version=UK_PACKAGE_VERSION,
        data_version=DATA_PACKAGE_VERSION,
        data_package_version=DATA_PACKAGE_VERSION,
        data_artifact_revision=DATA_ARTIFACT_REVISION,
        default_dataset=DEFAULT_DATASET,
        default_dataset_uri=DEFAULT_DATASET_URI,
        dataset_uris={
            DEFAULT_DATASET: DEFAULT_DATASET_URI,
            DENSE_DATASET: DENSE_DATASET_URI,
        },
    )


def uk_nation_regions() -> list[SimpleNamespace]:
    """Return stand-ins for the UK model's four nations, row filters on the default."""
    return [
        SimpleNamespace(
            code=code,
            label=value.replace("_", " ").title(),
            dataset_path=None,
            scoping_strategy=RowFilterStrategy(
                variable_name="country", variable_value=value
            ),
            parent_code=UK,
        )
        for code, value in UK_NATIONS
    ]


def outcome_of(call: Callable[[], object]) -> object:
    """Return what ``call`` returns, or ``"<ExceptionType>: <message>"`` on a raise."""
    try:
        return call()
    except Exception as error:  # noqa: BLE001  # the outcome is what the test asserts on
        return f"{type(error).__name__}: {error}"


def install_v2_cache_uk_inputs(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Replace every input of the v2 cache's UK plan and lookup with a fixed stand-in.

    Returns the API v2 and release bundles, the nation regions, the
    stand-in UK country module and the fake cache bucket.
    """
    # As in the US fixture: load the modules that bind .py's manifest helpers
    # by value before those helpers are replaced.
    import policyengine.tax_benefit_models.common.model_version
    import policyengine.tax_benefit_models.uk.datasets  # noqa: F401  # must load before the manifest stand-ins (see above)
    from policyengine.provenance import manifest as manifest_module

    installed_bundle = fixed_uk_installed_bundle()
    for module in (
        planned_simulations,
        precompute_planning,
        precompute_datasets,
        precompute_baselines,
        worker_simulation,
        local_area_datasets,
    ):
        if hasattr(module, "load_installed_bundle"):
            monkeypatch.setattr(
                module, "load_installed_bundle", lambda: installed_bundle
            )

    release = fixed_uk_release_bundle()
    for module in (release_bundle, simulation_runtime, region_resolution):
        monkeypatch.setattr(
            module, "get_country_release_bundle", lambda _country: release
        )

    monkeypatch.setattr(
        manifest_module,
        "resolve_dataset_reference",
        lambda _country, dataset: f"hf://policyengine/populace-uk/{dataset}.h5",
    )
    monkeypatch.setattr(
        manifest_module,
        "dataset_logical_name",
        lambda reference: reference.rsplit("/", 1)[-1].split(".h5", 1)[0],
    )

    # The release routes constituency and local-authority regions to the
    # dense dataset; every module that reads the routing by name sees it.
    for module in (uk_local_authority_metadata, local_area_datasets):
        monkeypatch.setattr(module, "uk_area_regions_routed", lambda: True)
        monkeypatch.setattr(
            module, "routed_uk_area_dataset_name", lambda: DENSE_DATASET
        )

    nations = uk_nation_regions()
    regions_by_code = {region.code: region for region in nations}

    def get_region(code: str) -> SimpleNamespace | None:
        """Return a nation, or any constituency as the routed release lists it."""
        if code.startswith("constituency/"):
            return SimpleNamespace(
                code=code,
                scoping_strategy=RowFilterStrategy(
                    variable_name="constituency_code_oa",
                    variable_value=code.removeprefix("constituency/"),
                ),
            )
        return regions_by_code.get(code)

    country_module = SimpleNamespace(
        model=SimpleNamespace(
            get_region=get_region,
            region_registry=SimpleNamespace(
                get_by_type=lambda region_type: (
                    list(nations) if region_type == "country" else []
                )
            ),
        )
    )
    for module in (
        planned_simulations,
        precompute_planning,
        precompute_datasets,
        simulation_runtime,
    ):
        if hasattr(module, "_country_module"):
            monkeypatch.setattr(
                module, "_country_module", lambda _country: country_module
            )

    cache_bucket = InMemoryCacheBucket()
    monkeypatch.setattr(store, "_default_client", lambda: cache_bucket)
    return SimpleNamespace(
        installed_bundle=installed_bundle,
        release_bundle=release,
        nations=nations,
        country_module=country_module,
        cache_bucket=cache_bucket,
    )
