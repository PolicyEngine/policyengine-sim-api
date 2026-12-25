"""Each API v2 worker image's last layer: its own country's prebuilt cache.

The images are built as ``v2_app`` declares them, with the installed release
bundle, so the contents each download step checks are the release's own.
"""

from __future__ import annotations

import sys

import pytest
from policyengine_simulation_executor.prebuilt_cache import precompute_planning
from test_v2_app import _load

WORKER_IMAGE_CACHES = (
    ("us_worker_image", "us", "PREBUILT_US_CACHE_MANIFEST_DIGEST"),
    ("uk_worker_image", "uk", "PREBUILT_UK_CACHE_MANIFEST_DIGEST"),
)


@pytest.mark.parametrize(
    ("image_name", "country", "digest_variable"),
    WORKER_IMAGE_CACHES,
    ids=[country for _image, country, _digest in WORKER_IMAGE_CACHES],
)
def test_each_worker_image_fetches_its_own_prebuilt_cache(
    monkeypatch, image_name: str, country: str, digest_variable: str
) -> None:
    module = _load(monkeypatch)
    images = sys.modules["src.modal.v2_images"]
    image = getattr(module, image_name)

    (fetch,) = [call for call in image.calls if call[0] == "run_function"]
    assert fetch[2]["args"] == images.CACHE_INPUTS[country]
    _bucket, _manifest, expected_contents = fetch[2]["args"]
    assert expected_contents == precompute_planning.expected_cache_contents(country)
    # The image's environment names only its own cache's digest, so a new
    # manifest of the other country's cache doesn't rebuild it.
    digest_names = {
        name
        for call in image.calls
        if call[0] == "env"
        for name in call[1]
        if name.endswith("CACHE_MANIFEST_DIGEST")
    }
    assert digest_names == {digest_variable}


def test_only_the_us_worker_image_names_the_state_source_bucket(monkeypatch) -> None:
    monkeypatch.setenv("V2_PREBUILT_CACHE_BUCKET", "cache-bucket")
    module = _load(monkeypatch)

    # The last layer, so a change to it rebuilds no layer that holds
    # prebuilt files.
    assert module.us_worker_image.calls[-1] == (
        "env",
        {"US_STATE_SOURCE_BUCKET": "cache-bucket"},
    )
    for image in (module.uk_worker_image, module.coordinator_image):
        assert not any(
            "US_STATE_SOURCE_BUCKET" in call[1]
            for call in image.calls
            if call[0] == "env"
        )


def test_the_coordinator_image_fetches_no_cache(monkeypatch) -> None:
    module = _load(monkeypatch)

    assert not any(call[0] == "run_function" for call in module.coordinator_image.calls)


def test_prebuilt_cache_fetch_has_room_for_the_state_datasets(monkeypatch) -> None:
    module = _load(monkeypatch)

    (fetch,) = [
        call for call in module.us_worker_image.calls if call[0] == "run_function"
    ]
    # The 105 national files plus a file per state for each precomputed year,
    # downloaded and hashed one after another; the main path allows the same.
    assert fetch[2]["timeout"] == 3600
