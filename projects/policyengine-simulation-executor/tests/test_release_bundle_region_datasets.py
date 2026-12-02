"""Tests for the dataset each region type loads, as the routing publisher records it.

The gateway names this dataset in a regional request's policyengine_bundle,
so a US state run is labelled with the ACS-local dataset it loads rather than
the national default.
"""

from types import SimpleNamespace

import pytest
from policyengine.provenance import get_release_manifest
from policyengine_simulation_executor import release_bundle as release_bundle_module
from policyengine_simulation_executor.release_bundle import (
    RegionDataset,
    get_region_datasets,
)

_NATIONAL_PATH = "releases/national/populace_us_2024.h5"
_LOCAL_PATH = "releases/local/populace_us_2024_acs_local.h5"
_NATIONAL_SHA256 = "a" * 64
_LOCAL_SHA256 = "b" * 64


def _reference(path: str, *, revision: str | None, sha256: str | None):
    return SimpleNamespace(path=path, revision=revision, sha256=sha256)


def _manifest(*, region_datasets: dict | None, datasets: dict) -> SimpleNamespace:
    manifest = SimpleNamespace(datasets=datasets)
    if region_datasets is not None:
        manifest.region_datasets = {
            region_type: SimpleNamespace(path_template=template)
            for region_type, template in region_datasets.items()
        }
    return manifest


@pytest.fixture
def us_release(monkeypatch):
    """Install a US release manifest built from the test's datasets."""

    def install(*, region_datasets: dict | None, datasets: dict | None = None):
        manifest = _manifest(
            region_datasets=region_datasets,
            datasets=datasets
            or {
                "populace_us_2024": _reference(
                    _NATIONAL_PATH, revision="national-rev", sha256=_NATIONAL_SHA256
                ),
                "populace_us_2024_acs_local": _reference(
                    _LOCAL_PATH, revision="local-rev", sha256=_LOCAL_SHA256.upper()
                ),
            },
        )
        monkeypatch.setattr(
            "policyengine.provenance.manifest.get_release_manifest",
            lambda _country: manifest,
        )
        monkeypatch.setattr(
            release_bundle_module,
            "get_country_release_bundle",
            lambda _country: SimpleNamespace(default_dataset="populace_us_2024"),
        )

    return install


def test_each_region_type_names_the_dataset_its_template_matches(us_release):
    us_release(
        region_datasets={
            "national": _NATIONAL_PATH,
            "state": _LOCAL_PATH,
            "congressional_district": _LOCAL_PATH,
        }
    )

    local = RegionDataset(
        dataset="populace_us_2024_acs_local",
        revision="local-rev",
        sha256=_LOCAL_SHA256,
    )
    assert get_region_datasets("US") == {
        "national": RegionDataset(
            dataset="populace_us_2024",
            revision="national-rev",
            sha256=_NATIONAL_SHA256,
        ),
        "state": local,
        "congressional_district": local,
    }


def test_per_region_templates_and_unknown_paths_are_left_out(us_release):
    us_release(
        region_datasets={
            "state": _LOCAL_PATH,
            "place": "releases/places/{place_fips}.h5",
            "county": "releases/counties/not_certified.h5",
        }
    )

    assert set(get_region_datasets("us")) == {"state"}


def test_the_default_dataset_owns_a_shared_path(us_release):
    us_release(
        region_datasets={"national": _NATIONAL_PATH},
        datasets={
            "a_copy": _reference(_NATIONAL_PATH, revision="r", sha256=None),
            "populace_us_2024": _reference(
                _NATIONAL_PATH, revision="national-rev", sha256=None
            ),
        },
    )

    assert get_region_datasets("us")["national"].dataset == "populace_us_2024"


def test_missing_pins_are_recorded_as_none(us_release):
    us_release(
        region_datasets={"state": _LOCAL_PATH},
        datasets={
            "populace_us_2024": _reference(
                _NATIONAL_PATH, revision="national-rev", sha256=_NATIONAL_SHA256
            ),
            "populace_us_2024_acs_local": _reference(
                _LOCAL_PATH, revision="", sha256="not-a-digest"
            ),
        },
    )

    assert get_region_datasets("us")["state"] == RegionDataset(
        dataset="populace_us_2024_acs_local", revision=None, sha256=None
    )


def test_a_manifest_without_region_datasets_records_none(us_release):
    us_release(region_datasets=None)

    assert get_region_datasets("us") == {}


@pytest.mark.parametrize("region_type", ["state", "congressional_district"])
def test_the_installed_bundle_routes_us_states_and_districts_to_their_dataset(
    region_type: str,
):
    """Match the installed manifest, which is what the routing publisher reads."""
    manifest = get_release_manifest("us")
    template = manifest.region_datasets[region_type].path_template

    recorded = get_region_datasets("us")[region_type]

    reference = manifest.datasets[recorded.dataset]
    assert reference.path == template
    assert recorded.dataset != manifest.default_dataset
    assert recorded.revision == reference.revision
    assert recorded.sha256 == reference.sha256
