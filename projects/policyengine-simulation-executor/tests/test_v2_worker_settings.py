"""Checks of the settings and secret names the v2 application's workers use."""

from __future__ import annotations

import importlib
import sys

import pytest
from fixtures.fake_modal import install_fake_modal


def _load(monkeypatch):
    """Import the v2 application, with its images, against the stand-in Modal."""
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    return importlib.import_module("src.modal.v2_app")


def test_v2_workers_read_their_buckets_from_the_v2_worker_secret(monkeypatch) -> None:
    module = _load(monkeypatch)

    assert module.worker_buckets_secret["args"] == ("policyengine-v2-worker-buckets",)
    assert module.worker_buckets_secret in module.worker_secrets


def test_v2_images_name_the_installed_bundle_and_the_v2_data_folder(
    monkeypatch,
) -> None:
    module = _load(monkeypatch)

    for image in (
        module.us_worker_image,
        module.uk_worker_image,
        module.coordinator_image,
    ):
        environment = {
            name: value
            for call in image.calls
            if call[0] == "env"
            for name, value in call[1].items()
        }
        assert environment["INSTALLED_BUNDLE_SHA256"] == (
            module.RESOLVED_BUNDLE.bundle_manifest_sha256
        )
        assert environment["POLICYENGINE_DATA_FOLDER"] == "/opt/policyengine/v2-data"
        # Nothing reads the bundle's per-country values from the image, so the
        # bundle digest is the only setting about the bundle it holds.
        assert not [
            name
            for name in environment
            if "BUNDLE" in name and name != "INSTALLED_BUNDLE_SHA256"
        ]


@pytest.mark.parametrize(
    "setting_name",
    ["EXPECTED_POLICYENGINE_VERSION", "EXPECTED_US_VERSION", "EXPECTED_UK_VERSION"],
)
def test_each_expected_package_version_is_checked_against_the_bundle(
    monkeypatch, setting_name: str
) -> None:
    monkeypatch.setenv(setting_name, "not-the-bundled-version")

    with pytest.raises(ValueError, match="does not match"):
        _load(monkeypatch)
