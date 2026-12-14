"""Tests for adding a Stage 12 v2 worker before the checks and its default after.

A deployment adds the release's worker to the v2 manifest before its checks,
leaving the default version alone, and moves the default after them.
"""

from __future__ import annotations

import pytest
from policyengine_simulation_contract.stage12_manifest import (
    ACTIVE_MANIFEST_KEY,
    LOCAL_AREA_REPORTS_MANIFEST_KEY,
    PRE_CACHE_MANIFEST_KEY,
    REGION_DATASETS_MANIFEST_KEY,
    SCHEMA_2_MANIFEST_KEY,
    V2_MANIFEST_KEYS,
    V2ManifestLoader,
    add_v2_worker,
    move_v2_default,
    pre_cache_manifest_payload,
    pre_region_datasets_manifest_payload,
    publish_v2_manifest,
    read_v2_manifest,
    schema_1_manifest_payload,
    schema_2_manifest_payload,
    v2_manifest_copies,
    version_before_default,
    write_v2_manifest,
)
from test_stage12_manifest import FakeStore, _worker

OLD = "5.2.0"
NEW = "5.3.0"


def _published(version: str = OLD):
    store = FakeStore()
    publish_v2_manifest(store=store, worker=_worker(version))
    return store


def test_adding_a_newer_worker_keeps_the_default():
    store = _published(OLD)

    manifest = add_v2_worker(current=read_v2_manifest(store), worker=_worker(NEW))

    assert manifest.default_version == OLD
    assert set(manifest.versions) == {OLD, NEW}
    assert manifest.generation == f"{NEW}:{_worker(NEW).application_name}"


def test_the_first_worker_becomes_the_default():
    manifest = add_v2_worker(current=None, worker=_worker(NEW))

    assert manifest.default_version == NEW
    assert set(manifest.versions) == {NEW}


def test_moving_the_default_to_a_newer_added_worker():
    added = add_v2_worker(
        current=read_v2_manifest(_published(OLD)), worker=_worker(NEW)
    )

    moved = move_v2_default(current=added, version=NEW)

    assert moved.default_version == NEW
    assert moved.versions == added.versions
    assert moved.generation == f"default:{NEW}:{_worker(NEW).application_name}"


def test_the_default_moves_to_an_older_worker_only_when_forced():
    added = add_v2_worker(
        current=read_v2_manifest(_published(NEW)), worker=_worker(OLD)
    )

    kept = move_v2_default(current=added, version=OLD)
    forced = move_v2_default(current=added, version=OLD, force_default=True)

    # A default that stays leaves the manifest as it was, generation included,
    # so its digest (and every Stage 12 identity built from it) stays too.
    assert kept == added
    assert forced.default_version == OLD


def test_the_default_cannot_move_to_a_worker_that_was_not_added():
    current = read_v2_manifest(_published(OLD))

    with pytest.raises(ValueError, match=f"no v2 worker {NEW!r} to make the default"):
        move_v2_default(current=current, version=NEW)


def test_writing_a_manifest_writes_each_readers_key_and_reads_back():
    store = FakeStore()
    manifest = add_v2_worker(current=None, worker=_worker(NEW))

    write_v2_manifest(store=store, manifest=manifest)

    assert store.writes == [
        (LOCAL_AREA_REPORTS_MANIFEST_KEY, manifest.model_dump(mode="json")),
        (SCHEMA_2_MANIFEST_KEY, schema_2_manifest_payload(manifest)),
        (REGION_DATASETS_MANIFEST_KEY, schema_1_manifest_payload(manifest)),
        (ACTIVE_MANIFEST_KEY, pre_region_datasets_manifest_payload(manifest)),
        (PRE_CACHE_MANIFEST_KEY, pre_cache_manifest_payload(manifest)),
    ]
    assert list(v2_manifest_copies(manifest).items()) == store.writes
    assert read_v2_manifest(store) == manifest
    assert V2ManifestLoader(store).resolve()[0] == NEW


def test_an_empty_store_has_no_manifest():
    assert read_v2_manifest(FakeStore()) is None


def test_the_manifest_keys_are_the_keys_a_write_writes_in_order():
    manifest = add_v2_worker(current=None, worker=_worker(NEW))

    assert tuple(v2_manifest_copies(manifest)) == V2_MANIFEST_KEYS


def _manifest_with_default(default: str, *versions: str):
    manifest = None
    for version in (default, *versions):
        manifest = add_v2_worker(current=manifest, worker=_worker(version))
    assert manifest is not None
    return move_v2_default(current=manifest, version=default, force_default=True)


def test_the_version_before_the_default_is_compared_by_number():
    """5.10.0 follows 5.9.0, and a version above the default doesn't count."""
    manifest = _manifest_with_default("5.10.0", "5.2.0", "5.9.0", "5.11.0")

    assert version_before_default(manifest) == "5.9.0"


def test_a_version_that_never_was_the_default_counts_as_the_one_before_it():
    """The manifest doesn't say which versions have been the default.

    Here 5.2.0 was the default, 5.3.0's deployment failed its checks, and
    5.4.0 then became the default. API v1, still on 5.2.0, is served by it,
    but its household containers start on demand.
    """
    manifest = _manifest_with_default(OLD, NEW, "5.4.0")

    moved = move_v2_default(current=manifest, version="5.4.0")

    assert version_before_default(moved) == NEW
    assert OLD in moved.versions


def test_a_redeployed_default_keeps_the_version_before_it():
    """It is read from the versions, so adding the default again changes nothing."""
    manifest = _manifest_with_default(NEW, OLD)

    redeployed = add_v2_worker(current=manifest, worker=_worker(NEW))

    assert version_before_default(redeployed) == OLD


def test_the_oldest_version_has_none_before_it():
    assert version_before_default(_manifest_with_default(OLD, NEW)) is None
