"""Pins of the v2 report app's US cache manifest: entry order, payload and digest.

Every expected value below is what ``main`` produced on 2026-11-25 (commit
6865dc2c) for the fixed inputs in ``fixtures.v2_cache_us_inputs``, with each
planned file stored in a fake bucket as the bytes ``v2-cache-pin:<path>``,
apart from the dated changes listed below. Moving the v2 cache onto the level
handlers keeps its manifest, so each value must stay unchanged.

The manifest records each file's image folder. On 2026-11-27 the folders
moved to the handlers' ``prebuilt/…`` folders, and year files and baselines
began to record theirs too (before, only state files did). That changed the
manifest's digest through the ``folder`` fields alone, so the digest is
pinned twice: without the folder fields
(``test_digest_without_the_image_folders``), unchanged since ``main`` until
2026-12-16, and in full (``TestImageFolders``), with the value of the new
layout.

On 2026-12-10 (task 2.1 · 4) the manifest began to list a current-law
baseline per state file, after the state files, as ``state_baseline``
entries. The entries listed before are unchanged, so the digests above are
pinned over them alone, and the full digest is pinned with the state
baselines too.

On 2026-12-16 (task E7 · 4) the manifest's schema and the schemas hashed
into each key took the names they have now (``manifest-1``, ``dataset-1``,
``state-dataset-1`` and ``baseline-1``). Every key digest that holds one
changed, a baseline's file name became one character shorter, and so every
digest of the manifest changed, and its pin with it. The entries and their
order are unchanged.

On 2026-12-18 (task 4.1 · 11) 2028 and 2029 joined the years, after 2025, so
the manifest lists 5 year files, 100 group baselines, 255 state files and 255
state baselines, and every digest of the whole manifest changed. The entries
of the first three years are unchanged.
"""

from __future__ import annotations

import json
from hashlib import sha256

import pytest
from fixtures.v2_cache_us_inputs import (
    STATE_LEVEL_DATASET,
    enable_fixed_spm,
    install_v2_cache_us_inputs,
)
from policyengine_simulation_executor.prebuilt_cache import keys, precompute
from policyengine_simulation_executor.prebuilt_cache.models import CacheManifest
from policyengine_simulation_executor.prebuilt_cache.store import PrebuiltCacheStore

BUCKET = "bucket-pins"
SPM_SUFFIX = "-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39"
YEAR_FILE_2026 = "aeb1c96678aa163b13193452d6ba65a116ac68ec7151212f9dd120dc3fbaa75f"
FIRST_BASELINE = "d399b477e5c947cef105853e18327374c727cbe7ff0abcde87f4e6e464a176b1"
ALASKA_2026 = "4a4c1d2b78a9eaa006f553706f23832489c49332b818cf204a41b4aabeb5bb88"
ALASKA_2026_BASELINE = (
    "7ce4906341cb2be3067efe740c443cc63033bfa1bc0567f4adb0fc2986aa4f7b"
)


def _stored_bytes(path: str) -> bytes:
    return f"v2-cache-pin:{path}".encode()


@pytest.fixture(scope="module")
def stored_plan():
    """Plan the fixed US inputs and store every planned file in the fake bucket."""
    with pytest.MonkeyPatch.context() as module_patch:
        inputs = install_v2_cache_us_inputs(module_patch)
        enable_fixed_spm(inputs)
        plan = precompute.plan_artifacts_impl(BUCKET)
        for entry in (*plan.datasets, *plan.baselines, *plan.state_datasets):
            inputs.cache_bucket.store(entry.path, _stored_bytes(entry.path))
        yield plan, inputs


@pytest.fixture(scope="module")
def manifest_payload(stored_plan):
    plan, _inputs = stored_plan
    return precompute.build_manifest(
        plan, PrebuiltCacheStore(BUCKET)
    ).canonical_payload()


def _without_state_baselines(payload: dict) -> dict:
    """Return the manifest as it was before it listed state baselines."""
    return {
        **payload,
        "artifacts": [
            item for item in payload["artifacts"] if item["type"] != "state_baseline"
        ],
    }


def test_lists_year_files_then_baselines_then_state_files_in_plan_order(
    stored_plan, manifest_payload
):
    plan, _inputs = stored_plan
    artifacts = manifest_payload["artifacts"]
    group_baselines = [
        entry for entry in plan.baselines if entry.segment_index is not None
    ]
    state_baselines = [entry for entry in plan.baselines if entry.segment_index is None]
    in_manifest_order = (
        *plan.datasets,
        *group_baselines,
        *plan.state_datasets,
        *state_baselines,
    )

    assert [item["type"] for item in artifacts] == (
        ["dataset"] * 5
        + ["baseline"] * 100
        + ["state_dataset"] * 255
        + ["state_baseline"] * 255
    )
    assert [item["path"] for item in artifacts] == [
        entry.path for entry in in_manifest_order
    ]
    assert [item["identity_digest"] for item in artifacts] == [
        entry.digest for entry in in_manifest_order
    ]


def test_records_each_stored_files_hash_and_size(manifest_payload):
    for item in manifest_payload["artifacts"]:
        payload = _stored_bytes(item["path"])
        assert item["content_sha256"] == sha256(payload).hexdigest()
        assert item["size_bytes"] == len(payload)


def test_the_top_level_fields(manifest_payload):
    assert {
        key: value for key, value in manifest_payload.items() if key != "artifacts"
    } == {
        "schema": "manifest-1",
        "country": "us",
        "years": [2026, 2027, 2025, 2028, 2029],
        "partition_sha256": (
            "25f8ed5bbcbe25592433b8bda46d73a4597f960f79ae8058f4eef33ed1e0e615"
        ),
        "bundle": {
            "bundle_manifest_sha256": "b" * 64,
            "policyengine_version": "6.20.0",
            "core_package_version": "3.33.3",
            "country_package_version": "2.2.2",
            "data_package_version": "1.4.0",
            "data_artifact_revision": "rev-default",
            "default_dataset": "populace_us_2024",
        },
    }


def test_digest_without_the_image_folders(manifest_payload):
    listed_before = _without_state_baselines(manifest_payload)
    without_folders = {
        **listed_before,
        "artifacts": [
            {key: value for key, value in item.items() if key != "folder"}
            for item in listed_before["artifacts"]
        ],
    }

    assert keys.canonical_digest(without_folders) == (
        "a41aa3975668bd6b76f72fb93f94643c63686ea3da8168a6737b64c7ccad0d2c"
    )


def test_the_exact_payload_of_a_one_entry_per_kind_plan(stored_plan):
    plan, _inputs = stored_plan
    alaska_baseline = next(
        entry for entry in plan.baselines if entry.segment_index is None
    )
    small_plan = plan.model_copy(
        update={
            "datasets": plan.datasets[:1],
            "baselines": (plan.baselines[0], alaska_baseline),
            "state_datasets": plan.state_datasets[:1],
        }
    )

    payload = precompute.build_manifest(
        small_plan, PrebuiltCacheStore(BUCKET)
    ).canonical_payload()

    assert payload["artifacts"] == [
        {
            "type": "dataset",
            "path": f"datasets/us/{YEAR_FILE_2026}/populace_us_2024_year_2026.h5",
            "filename": "populace_us_2024_year_2026.h5",
            "folder": "prebuilt/us/populace_us_2024/all",
            "year": 2026,
            "identity_digest": YEAR_FILE_2026,
            "content_sha256": (
                "3c85c68049d150ca2d9ff7c0d461a0c3e181832bcd1dfd2b0364dde8e0444104"
            ),
            "size_bytes": 119,
        },
        {
            "type": "baseline",
            "path": (
                f"baselines/us/{FIRST_BASELINE}/"
                f"baseline-1-d399b477e5c947ce{SPM_SUFFIX}.h5"
            ),
            "filename": f"baseline-1-d399b477e5c947ce{SPM_SUFFIX}.h5",
            "folder": "prebuilt/us/populace_us_2024/all",
            "year": 2026,
            "identity_digest": FIRST_BASELINE,
            "content_sha256": (
                "e5fb1860c7153536c4430441e3a8b469cb56c39e5591654b2008680000e9540f"
            ),
            "size_bytes": 190,
        },
        {
            "type": "state_dataset",
            "path": (
                f"state-datasets/us/{ALASKA_2026}/{STATE_LEVEL_DATASET}_year_2026.h5"
            ),
            "filename": f"{STATE_LEVEL_DATASET}_year_2026.h5",
            "folder": f"prebuilt/us/{STATE_LEVEL_DATASET}/AK",
            "state_code": "AK",
            "year": 2026,
            "identity_digest": ALASKA_2026,
            "content_sha256": (
                "b8efc28ead5a011a0f821089f4c79c1a49cae1c23242413656dd32dad4573a73"
            ),
            "size_bytes": 135,
        },
        {
            "type": "state_baseline",
            "path": (
                f"baselines/us/{ALASKA_2026_BASELINE}/"
                f"baseline-1-7ce4906341cb2be3{SPM_SUFFIX}.h5"
            ),
            "filename": f"baseline-1-7ce4906341cb2be3{SPM_SUFFIX}.h5",
            "folder": f"prebuilt/us/{STATE_LEVEL_DATASET}/AK",
            "state_code": "AK",
            "region": "state/ak",
            "year": 2026,
            "identity_digest": ALASKA_2026_BASELINE,
            "content_sha256": (
                "6ddeeab2b744fb0138ac616588de094234dba7a2b42b08cfc9d3449d57f36133"
            ),
            "size_bytes": 190,
        },
    ]
    assert CacheManifest.model_validate(payload).canonical_payload() == payload


def test_publishing_writes_the_canonical_bytes_once_under_their_digest(stored_plan):
    plan, inputs = stored_plan
    record_path = precompute.determinism_record_path(plan.baselines)
    inputs.cache_bucket.store(record_path, b"{}")
    try:
        digest = precompute.publish_manifest_impl(BUCKET, plan)
        manifest_path = f"manifests/{digest}.json"
        published = inputs.cache_bucket.objects[manifest_path]
        republished_digest = precompute.publish_manifest_impl(BUCKET, plan)
    finally:
        inputs.cache_bucket.objects.pop(record_path, None)
        inputs.cache_bucket.metadata.pop(record_path, None)

    payload = precompute.build_manifest(
        plan, PrebuiltCacheStore(BUCKET)
    ).canonical_payload()
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    assert published == canonical
    # The image download step checks the manifest's SHA-256 against this digest.
    assert sha256(published).hexdigest() == digest
    assert republished_digest == digest
    assert inputs.cache_bucket.objects[manifest_path] == published


def test_the_line_the_precompute_prints_for_the_deploy_job():
    assert precompute.MANIFEST_DIGEST_PREFIX == "PREBUILT_CACHE_MANIFEST_DIGEST="
    assert precompute.manifest_digest_line("d" * 64) == (
        "PREBUILT_CACHE_MANIFEST_DIGEST=" + "d" * 64
    )


class TestImageFolders:
    """The full digest, which covers each file's image folder.

    It was 0e2b95a1…bce3fe on ``main`` (6865dc2c), with state files in
    ``state-datasets/…`` and no folder for year files and baselines. This is
    the same manifest with every file in its ``prebuilt/…`` folder.
    """

    def test_full_digest(self, manifest_payload):
        assert keys.canonical_digest(_without_state_baselines(manifest_payload)) == (
            "3b64387e3522e31b924dd598772be7abfe30ef91c767940a91c2a2874c277fd0"
        )

    def test_full_digest_with_the_state_baselines(self, manifest_payload):
        assert keys.canonical_digest(manifest_payload) == (
            "485b098a6df646d9d5102129a6ec4cd704c771458efcb1b43cb6801ed762c9d2"
        )
