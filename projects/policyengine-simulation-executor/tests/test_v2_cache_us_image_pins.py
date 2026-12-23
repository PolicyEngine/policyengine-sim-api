"""Pins of the v2 report app's US image download step and its deploy-time check.

Every expected value below is what ``main`` produced on 2026-11-25 (commit
6865dc2c) for the fixed inputs in ``fixtures.v2_cache_us_inputs``, with each
planned file stored in a fake bucket as the bytes ``v2-cache-pin:<path>``.
The manifest is the one the precompute publishes for that plan, so these
pins run the plan, the manifest, ``fetch_prebuilt_cache`` (the image build's
download step) and ``_check_installed_cache`` (the deployed worker's check)
end to end.

What the download step accepts and refuses must stay unchanged when the v2
cache moves onto the level handlers: exactly 3 year files and 60 baselines,
the years 2026, 2027 and 2025 in that order, and each file's SHA-256 and
size. Since 2026-11-27 the step receives those years and counts from the
deploying machine (``EXPECTED_CONTENTS`` here) instead of holding them as
constants; what it accepts and refuses is unchanged. Where it places the
files is pinned apart, in ``TestImageFolders``: they moved to the handlers'
``prebuilt/…`` folders that day, in a commit of their own.

Since 2026-12-10 (task 2.1 · 4) the cache also holds one current-law
baseline per state file, listed as ``state_baseline`` entries that the 3 and
60 counts leave out. The deploying machine passes ``state_baselines: True``,
and the step then requires one state baseline for each state file's year and
state; the deploy-time check also loads the first year's first state
baseline. Everything pinned before that date was unchanged by it.

On 2026-12-18 (task 4.1 · 3) the 20 region groups were divided again for a
larger national build, so the partition digest the deploy-time check returns
was recorded again.

Since task 4.1 · 11 the years are 2026, 2027, 2025, 2028 and 2029, so the
step requires exactly 5 year files and 100 baselines, with 255 state files
and 255 state baselines. The tests of what it refuses are the same tests,
with the counts and years of five years.
"""

from __future__ import annotations

import json
from hashlib import sha256
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from fixtures.v2_cache_us_inputs import (
    BUNDLE_MANIFEST_SHA256,
    STATE_LEVEL_DATASET,
    enable_fixed_spm,
    install_v2_cache_us_inputs,
)
from policyengine_simulation_executor.prebuilt_cache import keys, precompute
from policyengine_simulation_executor.prebuilt_cache.store import PrebuiltCacheStore
from policyengine_simulation_executor.run_execution.partition import US_REGION_GROUPS
from src.modal.prebuilt_cache_image import fetch_prebuilt_cache

if TYPE_CHECKING:
    from pathlib import Path

BUCKET = "bucket-pins"
# What the deploying machine passes the download step for the US cache: the
# years and the year-file and baseline counts ``main`` held as constants, and
# whether each state file has a state baseline.
EXPECTED_CONTENTS = {
    "years": [2026, 2027, 2025, 2028, 2029],
    "artifact_counts": {"dataset": 5, "baseline": 100},
    "state_baselines": True,
}
MANIFEST_COPY = ".prebuilt-cache-manifest.json"
NATIONAL_FOLDER = "prebuilt/us/populace_us_2024/all"


def _stored_bytes(path: str) -> bytes:
    return f"v2-cache-pin:{path}".encode()


def _canonical_bytes(payload: dict) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


@pytest.fixture(scope="module")
def published():
    """Plan the fixed US inputs, store each planned file and build the manifest."""
    with pytest.MonkeyPatch.context() as module_patch:
        inputs = install_v2_cache_us_inputs(module_patch)
        enable_fixed_spm(inputs)
        plan = precompute.plan_artifacts_impl(BUCKET)
        for entry in (*plan.datasets, *plan.baselines, *plan.state_datasets):
            inputs.cache_bucket.store(entry.path, _stored_bytes(entry.path))
        manifest = precompute.build_manifest(
            plan, PrebuiltCacheStore(BUCKET)
        ).canonical_payload()
        yield SimpleNamespace(plan=plan, inputs=inputs, manifest=manifest)


@pytest.fixture
def image(published, monkeypatch, tmp_path):
    """Give a test an image data folder and a download into it, as deployed."""
    data_folder = tmp_path / "data"
    monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(data_folder))
    monkeypatch.setenv("INSTALLED_BUNDLE_SHA256", BUNDLE_MANIFEST_SHA256)

    def fetch(manifest: dict) -> None:
        monkeypatch.setenv(
            "PREBUILT_US_CACHE_MANIFEST_DIGEST", keys.canonical_digest(manifest)
        )
        fetch_prebuilt_cache(
            BUCKET,
            manifest,
            EXPECTED_CONTENTS,
            client=published.inputs.cache_bucket,
        )

    return SimpleNamespace(data_folder=data_folder, fetch=fetch)


def _files_under(folder: Path) -> list[Path]:
    return sorted(path for path in folder.rglob("*") if path.is_file())


def test_downloads_the_published_manifest_of_the_plan(published, image):
    image.fetch(published.manifest)

    h5_files = [
        path for path in _files_under(image.data_folder) if path.suffix == ".h5"
    ]
    assert len(h5_files) == 5 + 100 + 255 + 255
    copy = (image.data_folder / MANIFEST_COPY).read_bytes()
    assert copy == _canonical_bytes(published.manifest)
    assert sha256(copy).hexdigest() == keys.canonical_digest(published.manifest)


def _with_years(manifest: dict, years: list[int]) -> dict:
    return {**manifest, "years": years}


def _with_an_extra_artifact(manifest: dict, kind: str) -> dict:
    template = next(item for item in manifest["artifacts"] if item["type"] == kind)
    extra = {**template, "filename": f"extra-{template['filename']}", "year": 2030}
    return {**manifest, "artifacts": [*manifest["artifacts"], extra]}


def _without_the_first_artifact(manifest: dict, kind: str) -> dict:
    first = next(item for item in manifest["artifacts"] if item["type"] == kind)
    return {
        **manifest,
        "artifacts": [item for item in manifest["artifacts"] if item is not first],
    }


@pytest.mark.parametrize(
    ("change", "message"),
    [
        pytest.param(
            lambda manifest: _with_years(manifest, [2025, 2026, 2027, 2028, 2029]),
            "^Prebuilt cache manifest has an unexpected year set$",
            id="same-years-in-another-order",
        ),
        pytest.param(
            lambda manifest: _with_years(manifest, [2026, 2027, 2025]),
            "^Prebuilt cache manifest has an unexpected year set$",
            id="without-2028-and-2029",
        ),
        pytest.param(
            lambda manifest: _with_years(
                manifest, [2026, 2027, 2025, 2028, 2029, 2030]
            ),
            "^Prebuilt cache manifest has an unexpected year set$",
            id="a-sixth-year",
        ),
        pytest.param(
            lambda manifest: _with_an_extra_artifact(manifest, "dataset"),
            "^Prebuilt cache manifest has an unexpected artifact count$",
            id="six-year-files",
        ),
        pytest.param(
            lambda manifest: _without_the_first_artifact(manifest, "dataset"),
            "^Prebuilt cache manifest has an unexpected artifact count$",
            id="four-year-files",
        ),
        pytest.param(
            lambda manifest: _with_an_extra_artifact(manifest, "baseline"),
            "^Prebuilt cache manifest has an unexpected artifact count$",
            id="a-hundred-and-one-baselines",
        ),
        pytest.param(
            lambda manifest: _without_the_first_artifact(manifest, "state_baseline"),
            "^Prebuilt cache manifest's state baselines differ from its state "
            "datasets$",
            id="a-state-without-its-baseline",
        ),
    ],
)
def test_refuses_a_manifest_with_other_counts_or_years_before_downloading(
    published, image, change, message
):
    with pytest.raises(RuntimeError, match=message):
        image.fetch(change(published.manifest))

    assert not image.data_folder.exists() or _files_under(image.data_folder) == []


def test_refuses_a_file_of_another_size_and_leaves_none_of_it(published, image):
    baseline = published.plan.baselines[0]
    bucket = published.inputs.cache_bucket
    original = bucket.objects[baseline.path]
    bucket.objects[baseline.path] = original + b"-longer"
    try:
        with pytest.raises(
            RuntimeError, match=r"^Prebuilt cache artifact size differs$"
        ):
            image.fetch(published.manifest)
    finally:
        bucket.objects[baseline.path] = original

    assert not [
        path
        for path in _files_under(image.data_folder)
        if path.name.startswith(baseline.filename)
    ]
    assert not (image.data_folder / MANIFEST_COPY).exists()


class TestDeployTimeCheck:
    """``_check_installed_cache``: what a deployed US worker requires of its image."""

    def test_expects_the_planned_counts_and_years(self, published):
        from policyengine_simulation_executor import worker_validation
        from policyengine_simulation_executor.prebuilt_cache import (
            precompute_planning,
        )

        assert precompute_planning.expected_cache_contents("us") == (EXPECTED_CONTENTS)
        assert worker_validation.expected_state_dataset_count() == 255
        assert worker_validation.expected_state_baseline_count() == 255

    def test_accepts_the_downloaded_cache_and_reports_its_release(
        self, published, image, monkeypatch
    ):
        from policyengine_simulation_executor import worker_validation

        image.fetch(published.manifest)
        probes = []

        def calculate(simulation):
            probes.append(simulation)
            return SimpleNamespace(cache_outcome="hit")

        monkeypatch.setattr(worker_validation, "calculate_simulation_frames", calculate)
        digest = keys.canonical_digest(published.manifest)

        summary = worker_validation._check_installed_cache(digest)

        assert summary == {
            "manifest_sha256": digest,
            "partition_sha256": (
                "c0a5ae07eddfd39a4d2a850616d4972db78021e9a31b10d9b5c361e7a7728941"
            ),
            "years": [2026, 2027, 2025, 2028, 2029],
            "segment_count": 20,
            "dataset_count": 5,
            "baseline_count": 100,
        }
        group_probe, state_probe = probes
        assert group_probe.year == 2026
        assert group_probe.options == {"region_group": list(US_REGION_GROUPS[0])}
        assert state_probe.year == 2026
        assert state_probe.geography.region == "state/ak"
        assert state_probe.options == {}


class TestImageFolders:
    """Where the download step and the deploy-time check find each file.

    Until 2026-11-27 (``main`` at 6865dc2c) year files and baselines landed in
    the data folder itself and state files in ``state-datasets/<dataset>/
    <state>``. Every file now lands in its handler's ``prebuilt/…`` folder.
    """

    def test_year_files_and_baselines_land_in_the_national_folder(
        self, published, image
    ):
        image.fetch(published.manifest)

        group_baselines = [
            entry
            for entry in published.plan.baselines
            if entry.segment_index is not None
        ]
        for entry in (*published.plan.datasets, *group_baselines):
            destination = image.data_folder / NATIONAL_FOLDER / entry.filename
            assert destination.read_bytes() == _stored_bytes(entry.path)
        assert not list(image.data_folder.glob("*.h5"))

    def test_state_baselines_land_beside_their_state_files(self, published, image):
        image.fetch(published.manifest)

        state_baselines = [
            entry for entry in published.plan.baselines if entry.segment_index is None
        ]
        assert len(state_baselines) == 255
        for entry in state_baselines:
            folder = image.data_folder / "prebuilt" / "us" / STATE_LEVEL_DATASET
            destination = folder / entry.state_code / entry.filename
            assert destination.read_bytes() == _stored_bytes(entry.path)

    def test_state_files_land_in_their_state_folders(self, published, image):
        image.fetch(published.manifest)

        for entry in published.plan.state_datasets:
            destination = (
                image.data_folder
                / "prebuilt"
                / "us"
                / STATE_LEVEL_DATASET
                / entry.state_code
                / entry.filename
            )
            assert destination.read_bytes() == _stored_bytes(entry.path)

    def test_the_deploy_check_reads_its_probe_baseline_from_the_national_folder(
        self, published, image, monkeypatch
    ):
        from policyengine_simulation_executor import worker_validation

        image.fetch(published.manifest)
        checked = []
        original_check = worker_validation._check_dataset_access

        def check_dataset_access(path, expected_sha256):
            checked.append(path)
            original_check(path, expected_sha256)

        monkeypatch.setattr(
            worker_validation, "_check_dataset_access", check_dataset_access
        )
        monkeypatch.setattr(
            worker_validation,
            "calculate_simulation_frames",
            lambda _simulation: SimpleNamespace(cache_outcome="hit"),
        )

        worker_validation._check_installed_cache(
            keys.canonical_digest(published.manifest)
        )

        state_probe = next(
            entry for entry in published.plan.baselines if entry.segment_index is None
        )
        assert checked == [
            str(
                image.data_folder
                / NATIONAL_FOLDER
                / published.plan.baselines[0].filename
            ),
            str(
                image.data_folder
                / "prebuilt"
                / "us"
                / STATE_LEVEL_DATASET
                / "AK"
                / state_probe.filename
            ),
        ]
