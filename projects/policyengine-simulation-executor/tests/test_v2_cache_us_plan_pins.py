"""Pins of the v2 report app's US cache plan, and of the keys and store paths it uses.

Every expected value below is what ``main`` produced on 2026-11-25 (commit
6865dc2c) for the fixed inputs in ``fixtures.v2_cache_us_inputs``, apart from
the dated changes listed below. Moving the v2 cache (``prebuilt_cache``) onto
the level handlers must leave each value unchanged: the same years, year
files, state files and region-group baselines in the same order, with the
same keys and store paths.

The image folders a plan entry names are pinned apart, in ``TestImageFolders``:
they moved to the handlers' ``prebuilt/…`` folders on 2026-11-27, in a commit
of their own. On that date the years and the state targets also began to be
read through the handlers, as ``main``'s ``PRECOMPUTE_YEARS`` and
``state_dataset_targets`` were deleted; their values are unchanged. Any other
deliberate change to a key, path or digest updates its pinned value in a
commit of its own that says why.

Long lists are pinned by the SHA-256 of their canonical JSON (``_digest_of``)
plus their first entries in full, so a failure names the section that moved.

On 2026-12-10 (task 2.1 · 4) the plan began to add, after each year's 20
region-group baselines, a current-law baseline for each state on its state
year file, keyed (``baseline-1``) on that file's ``state-dataset-1`` identity.
The group baselines, year files and state files are unchanged. The
determinism record is named by every planned baseline, so its name changed.

On 2026-12-16 (task E7 · 4) the schema names hashed into each key took the
names they have now (``dataset-1``, ``state-dataset-1``, ``baseline-1``,
and ``repeat-check-1`` for the determinism record), so every digest, store
path and simulation ID that holds one changed, and its pin with it. The
years, the order of the entries and the inputs of each key are unchanged.

In task 4.1 · 3 the 20 region groups were divided again from a larger
national build (``prebuilt_cache.partition``, 2026-12-18), and .py moved to
6.28.9 (2026-12-22), whose US output plan, hashed into every baseline key,
holds the federal employer payroll taxes the US tax figure counts. So the
group list, the output plan's digest, every baseline's identity, the
partition's digest and the determinism record's name changed. The year files
and state files did not.
Then .py moved on to 6.28.10 (policyengine-us 2.177.3, policyengine-uk
3.12.3, policyengine-core 3.49.22), which changed none of these values.

In task 4.1 · 11, 2028 and 2029 joined the years, after 2025. The entries of
the first three years are unchanged; the last entries, the digests of the
whole lists and the determinism record's name changed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fixtures.v2_cache_us_inputs import (
    STATE_LEVEL_DATASET,
    US_STATE_FIPS,
    enable_fixed_spm,
    install_v2_cache_us_inputs,
)
from policyengine_simulation_executor.prebuilt_cache import keys, precompute
from policyengine_simulation_executor.prebuilt_cache.models import CacheBundleIdentity
from policyengine_simulation_executor.run_execution.partition import (
    US_REGION_GROUPS as PARTITION_GROUPS,
)

if TYPE_CHECKING:
    from policyengine_simulation_executor.prebuilt_cache.models import PrecomputePlan

BUCKET = "bucket-pins"
PLANNED_YEARS = [2026, 2027, 2025, 2028, 2029]
# The years planned before 2028 and 2029 were added on 2026-12-18.
YEARS_PLANNED_BEFORE = (2026, 2027, 2025)
FIXED_SPM_SELECTION = {
    "forecast_content_sha256": "a" * 64,
    "scenario": "ce_trend",
    "geography_kind": "national",
    "geography_id": None,
    "county_vintage": "2020",
    "as_of": None,
}
SPM_SUFFIX = "-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39"
# The output plan a report run's worker stores a current-law US run under.
OUTPUT_PLAN_SHA256 = "8c52646eebaef9941a1fb1860a74b18387a2c4cb4a1b354202879536bd74d675"

# The household-balanced partition of segmented national runs, in run order.
US_REGION_GROUPS = [
    ["state/il", "state/ms"],
    ["state/oh", "state/wv"],
    ["state/ks", "state/pa"],
    ["state/tx"],
    ["state/ut", "state/wa", "state/wy"],
    ["state/ia", "state/ny"],
    ["state/me", "state/nm", "state/tn"],
    ["state/ga", "state/id", "state/vt"],
    ["state/md", "state/ri", "state/va"],
    ["state/de", "state/in", "state/sc"],
    ["state/mo", "state/mt", "state/wi"],
    ["state/al", "state/hi", "state/mn"],
    ["state/fl", "state/nd"],
    ["state/ky", "state/nc", "state/sd"],
    ["state/ar", "state/dc", "state/ma"],
    ["state/ak", "state/mi", "state/nv"],
    ["state/la", "state/nh", "state/or"],
    ["state/az", "state/co", "state/ct"],
    ["state/ne", "state/nj", "state/ok"],
    ["state/ca"],
]


def _digest_of(entries: list) -> str:
    return keys.canonical_digest({"entries": entries})


def _dataset_rows(plan: PrecomputePlan) -> list[list]:
    return [
        [entry.year, entry.digest, entry.path, entry.filename]
        for entry in plan.datasets
    ]


def _group_baselines(plan: PrecomputePlan) -> list:
    return [entry for entry in plan.baselines if entry.segment_index is not None]


def _state_baselines(plan: PrecomputePlan) -> list:
    return [entry for entry in plan.baselines if entry.segment_index is None]


def _baseline_rows(plan: PrecomputePlan) -> list[list]:
    """Each region group's baseline identity, without its image folder."""
    return [
        [
            entry.year,
            entry.segment_index,
            list(entry.region_codes),
            entry.digest,
            entry.path,
            entry.filename,
            entry.simulation_id,
            entry.output_plan_sha256,
        ]
        for entry in _group_baselines(plan)
    ]


def _state_baseline_rows(plan: PrecomputePlan) -> list[list]:
    """Each state baseline's identity, with the state year file it is keyed on."""
    return [
        [
            entry.year,
            entry.state_code,
            list(entry.region_codes),
            entry.digest,
            entry.path,
            entry.filename,
            entry.simulation_id,
            entry.output_plan_sha256,
        ]
        for entry in _state_baselines(plan)
    ]


def _state_dataset_rows(plan: PrecomputePlan) -> list[list]:
    """Each state file's identity, without the image folder it lands in."""
    return [
        [
            entry.year,
            entry.state_code,
            entry.region,
            entry.dataset,
            entry.digest,
            entry.path,
            entry.filename,
        ]
        for entry in plan.state_datasets
    ]


@pytest.fixture(scope="module")
def us_inputs():
    with pytest.MonkeyPatch.context() as module_patch:
        inputs = install_v2_cache_us_inputs(module_patch)
        enable_fixed_spm(inputs)
        yield inputs


@pytest.fixture(scope="module")
def us_plan(us_inputs):
    return precompute.plan_artifacts_impl(BUCKET)


class TestUsPlan:
    """The plan ``plan_artifacts_impl`` makes for a bundle with an SPM capability."""

    def test_plans_the_five_years_in_submission_order(self, us_plan):
        from policyengine_simulation_executor.prebuilt_cache.levels import (
            prebuilt_for,
        )

        assert list(us_plan.years) == PLANNED_YEARS
        assert list(prebuilt_for("us").years) == PLANNED_YEARS

    def test_plans_the_default_dataset_year_file_for_each_year(self, us_plan):
        assert _dataset_rows(us_plan) == [
            [
                2026,
                "aeb1c96678aa163b13193452d6ba65a116ac68ec7151212f9dd120dc3fbaa75f",
                "datasets/us/aeb1c96678aa163b13193452d6ba65a116ac68ec7151212f9dd120dc3fbaa75f/populace_us_2024_year_2026.h5",
                "populace_us_2024_year_2026.h5",
            ],
            [
                2027,
                "eecf0fc8dda494092c4f0d485533a58eb37bd23c95416bed8e5b8220fb7fc23a",
                "datasets/us/eecf0fc8dda494092c4f0d485533a58eb37bd23c95416bed8e5b8220fb7fc23a/populace_us_2024_year_2027.h5",
                "populace_us_2024_year_2027.h5",
            ],
            [
                2025,
                "d16d7de0f2c33766190e0d83ba820482c505e2f2a157799f1ac149ef7344ecb6",
                "datasets/us/d16d7de0f2c33766190e0d83ba820482c505e2f2a157799f1ac149ef7344ecb6/populace_us_2024_year_2025.h5",
                "populace_us_2024_year_2025.h5",
            ],
            [
                2028,
                "2aaac51a2fa86656cc62a6cda7a14d29586f4d0563ee9e357205f6bc198d0af5",
                "datasets/us/2aaac51a2fa86656cc62a6cda7a14d29586f4d0563ee9e357205f6bc198d0af5/populace_us_2024_year_2028.h5",
                "populace_us_2024_year_2028.h5",
            ],
            [
                2029,
                "d082fbd2eccdd6443d9e0774a2d315dde3ae929aa03cd87869b65ece07e7da76",
                "datasets/us/d082fbd2eccdd6443d9e0774a2d315dde3ae929aa03cd87869b65ece07e7da76/populace_us_2024_year_2029.h5",
                "populace_us_2024_year_2029.h5",
            ],
        ]

    def test_plans_one_baseline_per_year_and_region_group_in_order(self, us_plan):
        assert [list(group) for group in PARTITION_GROUPS] == US_REGION_GROUPS
        assert [
            [entry.year, entry.segment_index, list(entry.region_codes)]
            for entry in _group_baselines(us_plan)
        ] == [
            [year, index, group]
            for year in PLANNED_YEARS
            for index, group in enumerate(US_REGION_GROUPS)
        ]

    def test_every_baseline_is_keyed_on_the_stored_output_plan(self, us_plan):
        assert {entry.output_plan_sha256 for entry in us_plan.baselines} == {
            OUTPUT_PLAN_SHA256
        }

    def test_pins_every_baseline_identity(self, us_plan):
        rows = _baseline_rows(us_plan)
        assert rows[0] == [
            2026,
            0,
            ["state/il", "state/ms"],
            "accaab95a17fae3bcc94c5480c7eb0abed34afef93f0d6adea607f878bae21d7",
            "baselines/us/accaab95a17fae3bcc94c5480c7eb0abed34afef93f0d6adea607f878bae21d7/"
            f"baseline-1-accaab95a17fae3b{SPM_SUFFIX}.h5",
            f"baseline-1-accaab95a17fae3b{SPM_SUFFIX}.h5",
            "baseline-1-accaab95a17fae3b",
            OUTPUT_PLAN_SHA256,
        ]
        assert rows[-1] == [
            2029,
            19,
            ["state/ca"],
            "31a98ba830995aacc974d82d12aab64cff5fc52d932af7f8e17ffb3aa2f3985b",
            "baselines/us/31a98ba830995aacc974d82d12aab64cff5fc52d932af7f8e17ffb3aa2f3985b/"
            f"baseline-1-31a98ba830995aac{SPM_SUFFIX}.h5",
            f"baseline-1-31a98ba830995aac{SPM_SUFFIX}.h5",
            "baseline-1-31a98ba830995aac",
            OUTPUT_PLAN_SHA256,
        ]
        assert _digest_of(rows) == (
            "66b50654b569a9e112855ffeca8508c3d44b9ef98f56b859a6982c565ee45be9"
        )

    @pytest.mark.parametrize(
        ("rows_of", "recorded_digest"),
        [
            pytest.param(
                _baseline_rows,
                "10d0905fe627d8ffdcd2db7c997927406b5de4f26a9588446d5e5211f08889eb",
                id="group-baselines",
            ),
            pytest.param(
                _state_baseline_rows,
                "2268dca219df39249e8c3be4a41d2c3fbc61332cec2756f04047a36d37d8f0e0",
                id="state-baselines",
            ),
            pytest.param(
                _state_dataset_rows,
                "6cd58ee1667d58acf7b73e5790785883ff8785140081b92834006cc80b2fa3b6",
                id="state-datasets",
            ),
        ],
    )
    def test_the_years_planned_before_keep_their_identities(
        self, us_plan, rows_of, recorded_digest
    ):
        """The digests recorded when the plan held only these three years.

        Their files keep their names, so a deployment finds them stored and
        calculates only 2028 and 2029.
        """
        rows = [row for row in rows_of(us_plan) if row[0] in YEARS_PLANNED_BEFORE]

        assert _digest_of(rows) == recorded_digest

    def test_plans_each_years_state_baselines_after_its_groups(self, us_plan):
        state_codes = sorted(state_code for state_code, _fips in US_STATE_FIPS)
        assert [
            [entry.year, entry.segment_index is None] for entry in us_plan.baselines
        ] == [
            [year, is_state]
            for year in PLANNED_YEARS
            for is_state in [False] * 20 + [True] * len(state_codes)
        ]
        assert [
            [entry.year, entry.state_code, list(entry.region_codes)]
            for entry in _state_baselines(us_plan)
        ] == [
            [year, state_code, [f"state/{state_code.lower()}"]]
            for year in PLANNED_YEARS
            for state_code in state_codes
        ]

    def test_keys_each_state_baseline_on_its_state_year_file(self, us_inputs, us_plan):
        alaska = _state_baselines(us_plan)[0]
        state_year_file = keys.collect_state_dataset_identity(
            us_inputs.installed_bundle,
            country="us",
            year=2026,
            dataset=STATE_LEVEL_DATASET,
            state_code="AK",
            state_fips=2,
            filter_variable="state_fips",
        )
        expected_identity = keys.BaselineCacheIdentity(
            dataset=state_year_file,
            region_codes=("state/ak",),
            scope_key="row_filter:state_fips=2",
            output_plan_sha256=OUTPUT_PLAN_SHA256,
            spm=FIXED_SPM_SELECTION,
        )
        assert state_year_file.digest == us_plan.state_datasets[0].digest
        assert alaska.digest == expected_identity.digest
        assert alaska.simulation_id == expected_identity.simulation_id
        assert alaska.filename == expected_identity.filename

    def test_pins_every_state_baseline_identity(self, us_plan):
        rows = _state_baseline_rows(us_plan)
        assert rows[0] == [
            2026,
            "AK",
            ["state/ak"],
            "9446876832921156d31df6a15466ce9eca619b74eed8f5f52208534f2ac9f9f3",
            "baselines/us/9446876832921156d31df6a15466ce9eca619b74eed8f5f52208534f2ac9f9f3/"
            f"baseline-1-9446876832921156{SPM_SUFFIX}.h5",
            f"baseline-1-9446876832921156{SPM_SUFFIX}.h5",
            "baseline-1-9446876832921156",
            OUTPUT_PLAN_SHA256,
        ]
        assert rows[-1][:2] == [2029, "WY"]
        assert _digest_of(rows) == (
            "ca08eb0fc37d892190b6850b980c69aa2fe4d514b76917422fe9ab3ce6de9144"
        )

    def test_plans_a_state_level_year_file_per_year_and_state(self, us_plan):
        state_codes = sorted(state_code for state_code, _fips in US_STATE_FIPS)
        assert len(us_plan.state_datasets) == 255
        assert [[entry.year, entry.state_code] for entry in us_plan.state_datasets] == [
            [year, state_code] for year in PLANNED_YEARS for state_code in state_codes
        ]
        for entry in us_plan.state_datasets:
            assert entry.region == f"state/{entry.state_code.lower()}"
            assert entry.dataset == STATE_LEVEL_DATASET
            assert entry.filename == f"{STATE_LEVEL_DATASET}_year_{entry.year}.h5"

    def test_pins_every_state_level_year_file_identity(self, us_plan):
        rows = _state_dataset_rows(us_plan)
        assert rows[0] == [
            2026,
            "AK",
            "state/ak",
            STATE_LEVEL_DATASET,
            "4a4c1d2b78a9eaa006f553706f23832489c49332b818cf204a41b4aabeb5bb88",
            "state-datasets/us/4a4c1d2b78a9eaa006f553706f23832489c49332b818cf204a41b4aabeb5bb88/"
            f"{STATE_LEVEL_DATASET}_year_2026.h5",
            f"{STATE_LEVEL_DATASET}_year_2026.h5",
        ]
        assert _digest_of(rows) == (
            "7b401d7d441c11e3d44d78c796bc8b5d0628e34416b78da27fdcc224b29a3473"
        )

    def test_records_the_installed_bundle_and_partition(self, us_plan):
        assert us_plan.bundle == CacheBundleIdentity(
            bundle_manifest_sha256="b" * 64,
            policyengine_version="6.20.0",
            core_package_version="3.33.3",
            country_package_version="2.2.2",
            data_package_version="1.4.0",
            data_artifact_revision="rev-default",
            default_dataset="populace_us_2024",
        )
        assert us_plan.partition_sha256 == (
            "c0a5ae07eddfd39a4d2a850616d4972db78021e9a31b10d9b5c361e7a7728941"
        )
        assert us_plan.determinism_verified is False
        assert us_plan.schema_version == 1

    def test_names_the_determinism_record_by_the_planned_baselines(self, us_plan):
        assert precompute.determinism_record(us_plan.baselines) == {
            "schema": "repeat-check-1",
            "baselines": [entry.digest for entry in us_plan.baselines],
        }
        # 63f3756f…68a2aa before the plan held state baselines, and
        # 3c4ac9f9…a391ef before it held 2028 and 2029.
        assert precompute.determinism_record_path(us_plan.baselines) == (
            "determinism/us/"
            "e763cc5144cc242f36edb24a80a97f396b32794f62530b995d70eb4a1b075813.json"
        )

    def test_selects_every_entry_of_a_cold_plan_in_plan_order(self, us_plan):
        work = precompute.select_work(us_plan)

        assert work.datasets == us_plan.datasets
        assert work.baselines == us_plan.baselines
        assert work.state_datasets == us_plan.state_datasets


class TestStateTargets:
    """The US states whose requests load a non-default dataset."""

    def test_targets_every_state_by_code_with_its_row_filter(self, us_inputs):
        from policyengine_simulation_executor.prebuilt_cache.levels import (
            DatasetLevel,
            prebuilt_for,
        )

        handler = prebuilt_for("us").handlers[DatasetLevel.STATE]
        targets = handler.year_file_targets(2026)

        assert [
            [
                target.subset.region,
                target.subset.code,
                target.subset.value,
                target.subset.variable,
                target.dataset,
            ]
            for target in targets
        ] == [
            [
                f"state/{state_code.lower()}",
                state_code,
                state_fips,
                "state_fips",
                STATE_LEVEL_DATASET,
            ]
            for state_code, state_fips in sorted(US_STATE_FIPS)
        ]
        assert all(target.subset.scoping_strategy is not None for target in targets)


def test_a_plan_marks_what_the_bucket_already_holds(monkeypatch):
    """Each entry records its own presence; a stored record marks the plan verified."""
    inputs = install_v2_cache_us_inputs(monkeypatch)
    enable_fixed_spm(inputs)
    cold = precompute.plan_artifacts_impl(BUCKET)
    stored_paths = [
        cold.datasets[1].path,
        cold.baselines[21].path,
        cold.state_datasets[100].path,
        precompute.determinism_record_path(cold.baselines),
    ]
    for path in stored_paths:
        inputs.cache_bucket.store(path, b"stored")

    warm = precompute.plan_artifacts_impl(BUCKET)
    work = precompute.select_work(warm)

    assert [entry.exists for entry in warm.datasets] == [
        False,
        True,
        False,
        False,
        False,
    ]
    assert [index for index, entry in enumerate(warm.baselines) if entry.exists] == [21]
    assert [
        index for index, entry in enumerate(warm.state_datasets) if entry.exists
    ] == [100]
    assert warm.determinism_verified is True
    assert len(work.datasets) == 4
    assert cold.baselines[21] not in work.baselines
    # 355 planned baselines: 100 region groups and 255 states.
    assert len(work.baselines) == 354
    assert len(work.state_datasets) == 254


class TestKeys:
    """The ``dataset-1``, ``state-dataset-1`` and ``baseline-1`` keys and paths."""

    def test_schema_labels(self):
        assert keys.DATASET_SCHEMA == "dataset-1"
        assert keys.STATE_DATASET_SCHEMA == "state-dataset-1"
        assert keys.BASELINE_SCHEMA == "baseline-1"
        assert keys.CURRENT_LAW_POLICY == "current-law"

    def test_year_file_key(self, us_inputs, us_plan):
        identity = keys.collect_dataset_identity(
            us_inputs.installed_bundle, country="us", year=2026
        )

        assert identity.payload == {
            "schema": "dataset-1",
            "country": "us",
            "dataset": "populace_us_2024",
            "year": 2026,
            "source_sha256": "1" * 64,
            "data_artifact_revision": "rev-default",
            "data_package_version": "1.4.0",
            "country_package_version": "2.2.2",
            "core_package_version": "3.33.3",
            "policyengine_version": "6.20.0",
            "bundle_manifest_sha256": "b" * 64,
        }
        assert identity.digest == us_plan.datasets[0].digest
        assert identity.store_path == (
            f"datasets/us/{identity.digest}/populace_us_2024_year_2026.h5"
        )

    def test_state_file_key(self, us_inputs):
        identity = keys.collect_state_dataset_identity(
            us_inputs.installed_bundle,
            country="us",
            year=2026,
            dataset=STATE_LEVEL_DATASET,
            state_code="ca",
            state_fips=6,
            filter_variable="state_fips",
        )

        assert identity.payload == {
            "schema": "state-dataset-1",
            "country": "us",
            "dataset": STATE_LEVEL_DATASET,
            "year": 2026,
            "source_sha256": "2" * 64,
            "data_artifact_revision": "rev-local",
            "data_package_version": "1.4.0",
            "country_package_version": "2.2.2",
            "core_package_version": "3.33.3",
            "policyengine_version": "6.20.0",
            "bundle_manifest_sha256": "b" * 64,
            "state_code": "CA",
            "state_fips": 6,
            "filter_variable": "state_fips",
        }
        assert identity.digest == (
            "8c62f0aca4052eca9604c5d639a450c9f77071b08aa3c95931cf97a2c561c09b"
        )
        assert identity.store_path == (
            f"state-datasets/us/{identity.digest}/{STATE_LEVEL_DATASET}_year_2026.h5"
        )

    def test_region_group_baseline_key(self, us_inputs, us_plan):
        from policyengine_simulation_executor.prebuilt_cache import precompute_planning

        _simulation, identity = precompute_planning.baseline_identity(
            2026, tuple(US_REGION_GROUPS[0])
        )

        assert identity.payload == {
            "schema": "baseline-1",
            "country": "us",
            "dataset_digest": us_plan.datasets[0].digest,
            "region_codes": ["state/il", "state/ms"],
            "scope_key": (
                "region_group:row_filter:state_fips=17|row_filter:state_fips=28"
            ),
            "output_plan_sha256": OUTPUT_PLAN_SHA256,
            "spm": FIXED_SPM_SELECTION,
            "policy": "current-law",
        }
        assert identity.digest == us_plan.baselines[0].digest
        assert identity.simulation_id == "baseline-1-accaab95a17fae3b"
        # .py names a US baseline's file by its ID and its SPM selection.
        assert identity.storage_id == f"baseline-1-accaab95a17fae3b{SPM_SUFFIX}"
        assert f"-spm-{keys.canonical_digest(FIXED_SPM_SELECTION)}" == SPM_SUFFIX
        assert identity.store_path == (
            f"baselines/us/{identity.digest}/{identity.storage_id}.h5"
        )


class TestImageFolders:
    """Where each planned file sits in the worker image.

    Until 2026-11-27 (``main`` at 6865dc2c) a state file sat in
    ``state-datasets/<dataset>/<state>`` and year files and baselines named no
    folder: they sat in the image data folder itself. Every file now sits in
    its handler's ``prebuilt/<country>/<dataset>/<state or "all">`` folder,
    and a baseline beside the year file it was computed on.
    """

    def test_state_files_land_in_their_state_folders(self, us_plan):
        assert [entry.folder for entry in us_plan.state_datasets] == [
            f"prebuilt/us/{STATE_LEVEL_DATASET}/{entry.state_code}"
            for entry in us_plan.state_datasets
        ]

    def test_year_files_and_group_baselines_land_in_the_national_folder(self, us_plan):
        assert {
            entry.folder for entry in (*us_plan.datasets, *_group_baselines(us_plan))
        } == {"prebuilt/us/populace_us_2024/all"}

    def test_state_baselines_land_beside_their_state_files(self, us_plan):
        state_folders = {
            (entry.year, entry.state_code): entry.folder
            for entry in us_plan.state_datasets
        }
        assert [entry.folder for entry in _state_baselines(us_plan)] == [
            state_folders[(entry.year, entry.state_code)]
            for entry in _state_baselines(us_plan)
        ]
