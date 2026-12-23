"""Pins of the US precompute plan, and of the keys and store paths it uses.

Two kinds of pin, for the fixed inputs in ``fixtures.us_prebuilt_inputs``:

* **What is built**, recorded from ``main`` on 2026-11-25 (commit 544ff628)
  before the level handlers: the years, the 20 groups of states in order, the
  51 states sorted by code, each file's dataset, year, state and region, and
  which entries ``select_work`` picks. These must not change. Each state's
  current-law baseline on its own year file was added on 2026-12-09, after
  each year's 20 group baselines; the group entries are pinned on their own,
  as before. On 2026-12-18 (task 4.1 · 3) the 20 groups were divided again
  from a larger national build (``prebuilt_cache.partition``), which changed
  the group list and the group baselines' names below, and nothing else.
  The years 2028 and 2029 were added after 2025 in task 4.1 · 11: the
  entries of the first three years are unchanged.
* **How it is named** — every digest, store path, simulation ID and image
  folder. The approved 1.6 · 1 design (section 2) replaced the ``ds1``,
  ``sds1`` and ``bl1`` keys with ``yf1`` and ``bl3`` and moved image files to
  ``prebuilt/``, so these values were recorded from the new code, and pin
  that layout from here on.

Long lists are pinned by the SHA-256 of their canonical JSON (``_digest_of``)
plus their first entries in full, so a failure names the section that moved.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fixtures.us_prebuilt_inputs import (
    US_STATE_FIPS,
    enable_fixed_spm_capability,
    install_us_prebuilt_inputs,
)
from policyengine_simulation_executor import artifact_keys, precompute
from policyengine_simulation_executor.prebuilt_cache.levels import DatasetLevel
from policyengine_simulation_executor.precompute_models import BundleVersionIdentity

if TYPE_CHECKING:
    from policyengine_simulation_executor.precompute_models import (
        BaselinePlanEntry,
        PrecomputePlan,
    )

BUCKET = "bucket-pins"
PLANNED_YEARS = [2026, 2027, 2025, 2028, 2029]
# The years planned before 2028 and 2029 were added on 2026-12-18.
YEARS_PLANNED_BEFORE = (2026, 2027, 2025)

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
STATE_CODES = sorted(state_code for state_code, _fips in US_STATE_FIPS)

# Recorded from the new code on 2026-11-26 for the fixed inputs.
RECORDED_NATIONAL_ROWS = [
    [
        2026,
        "56982f3075d99409fc40edca6e1b9265feef6442a2c881fe2962d865db806f55",
        "year-files/us/56982f3075d99409fc40edca6e1b9265feef6442a2c881fe2962d865db806f55/populace_cps_year_2026.h5",
        "populace_cps_year_2026.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2027,
        "a220e74587d1eecb46e395d6a6a71423f5494f6eee298b8c5658eadaa28cd786",
        "year-files/us/a220e74587d1eecb46e395d6a6a71423f5494f6eee298b8c5658eadaa28cd786/populace_cps_year_2027.h5",
        "populace_cps_year_2027.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2025,
        "c7de61261d1ddd0fffe81153bb7604a1690aad7b9041b5a7aaa6be740b21eefa",
        "year-files/us/c7de61261d1ddd0fffe81153bb7604a1690aad7b9041b5a7aaa6be740b21eefa/populace_cps_year_2025.h5",
        "populace_cps_year_2025.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2028,
        "353aa60e0b1f674841c9adddd6529042fcdaa336a160a97c88a4f113825e8817",
        "year-files/us/353aa60e0b1f674841c9adddd6529042fcdaa336a160a97c88a4f113825e8817/populace_cps_year_2028.h5",
        "populace_cps_year_2028.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2029,
        "974db059eccc703697483c2feb82b092c3e95dc08cedf19018c6bc43cbdaa8c5",
        "year-files/us/974db059eccc703697483c2feb82b092c3e95dc08cedf19018c6bc43cbdaa8c5/populace_cps_year_2029.h5",
        "populace_cps_year_2029.h5",
        "prebuilt/us/populace_cps/all",
    ],
]
RECORDED_FIRST_STATE = [
    2026,
    "AK",
    "state/ak",
    "populace_cps_local",
    "305094a4f28987777a645186f82d63e241ac509df152bd91b4eb45c2cdbf8e2f",
    "year-files/us/305094a4f28987777a645186f82d63e241ac509df152bd91b4eb45c2cdbf8e2f/populace_cps_local_year_2026.h5",
    "populace_cps_local_year_2026.h5",
    "prebuilt/us/populace_cps_local/AK",
]
RECORDED_STATES_DIGEST = (
    "6192bb84fc73e3024038b673949efd68877386b92c71f23667652d38851597f6"
)
RECORDED_FIRST_BASELINE = [
    2026,
    ["state/il", "state/ms"],
    "region_group/state/il+state/ms",
    "4f031d875697676ed97d0bd5b6fb049a94442714e31b2c70a11d0c8db8e809c7",
    "baselines/us/4f031d875697676ed97d0bd5b6fb049a94442714e31b2c70a11d0c8db8e809c7/bl3-4f031d875697676e.h5",
    "bl3-4f031d875697676e",
    "bl3-4f031d875697676e",
    "year-files/us/56982f3075d99409fc40edca6e1b9265feef6442a2c881fe2962d865db806f55/populace_cps_year_2026.h5",
    "prebuilt/us/populace_cps/all",
]
RECORDED_BASELINES_DIGEST = (
    "0446529eb2715e0124f8fdf6a831e18036cba5f620c993e908e192f467b44b3c"
)
RECORDED_SPM_NATIONAL_ROWS = [
    [
        2026,
        "8370022a270fea66460788e1f282dbabc281a82fb1864ae9eed57ecb8be96186",
        "year-files/us/8370022a270fea66460788e1f282dbabc281a82fb1864ae9eed57ecb8be96186/populace_cps_year_2026.h5",
        "populace_cps_year_2026.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2027,
        "7a4fd448280a04398768d1f3860902847a17048ae65fb2f25997094f1f2841dd",
        "year-files/us/7a4fd448280a04398768d1f3860902847a17048ae65fb2f25997094f1f2841dd/populace_cps_year_2027.h5",
        "populace_cps_year_2027.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2025,
        "f15bd311ac06202000ca60537dcc5403f67793da52d364b45271c5a8a7744561",
        "year-files/us/f15bd311ac06202000ca60537dcc5403f67793da52d364b45271c5a8a7744561/populace_cps_year_2025.h5",
        "populace_cps_year_2025.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2028,
        "d64a88f4d1a219dc1eb9c9cb50d9529f0f396284297d191f8d1e392233005b3e",
        "year-files/us/d64a88f4d1a219dc1eb9c9cb50d9529f0f396284297d191f8d1e392233005b3e/populace_cps_year_2028.h5",
        "populace_cps_year_2028.h5",
        "prebuilt/us/populace_cps/all",
    ],
    [
        2029,
        "124340798c9d4c73fa49bc6da1b763ec611890d8015a33783380e39842c6c96b",
        "year-files/us/124340798c9d4c73fa49bc6da1b763ec611890d8015a33783380e39842c6c96b/populace_cps_year_2029.h5",
        "populace_cps_year_2029.h5",
        "prebuilt/us/populace_cps/all",
    ],
]
RECORDED_SPM_FIRST_STATE = [
    2026,
    "AK",
    "state/ak",
    "populace_cps_local",
    "52fa02df9d44edafdd94bf984bb1e44d9c03522f0d928252e0465220e06adfbe",
    "year-files/us/52fa02df9d44edafdd94bf984bb1e44d9c03522f0d928252e0465220e06adfbe/populace_cps_local_year_2026.h5",
    "populace_cps_local_year_2026.h5",
    "prebuilt/us/populace_cps_local/AK",
]
RECORDED_SPM_STATES_DIGEST = (
    "58c1dc3184fdd1dd2151c87e31f8d9304c9f9344eb4cfcc31c726236ca0d90e3"
)
RECORDED_SPM_FIRST_BASELINE = [
    2026,
    ["state/il", "state/ms"],
    "region_group/state/il+state/ms",
    "af4649e07f3318ae12ae8beec77cb2190b7c2c0e417eecb2bfab09a7047233cc",
    "baselines/us/af4649e07f3318ae12ae8beec77cb2190b7c2c0e417eecb2bfab09a7047233cc/bl3-af4649e07f3318ae-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39.h5",
    "bl3-af4649e07f3318ae",
    "bl3-af4649e07f3318ae-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39",
    "year-files/us/8370022a270fea66460788e1f282dbabc281a82fb1864ae9eed57ecb8be96186/populace_cps_year_2026.h5",
    "prebuilt/us/populace_cps/all",
]
RECORDED_SPM_BASELINES_DIGEST = (
    "f213db624857251912d964fc0deee57c245c006658e4707167cd64e6f85cadff"
)

# Recorded on 2026-12-09 for the fixed inputs, when state baselines were
# added: each keyed by its state's region code and row filter, on its state's
# year file. They need the state level's fixed baseline IDs
# (``UsStateHandler.baseline_scope``); without them the plan stops at the
# first state baseline, and no value can be recorded.
RECORDED_FIRST_STATE_BASELINE = [
    2026,
    "state/ak",
    "state/ak",
    "f9fb9f08e0f6679cb4a5c96c86a5685f8506165d3190745e17f477416a94450a",
    "baselines/us/f9fb9f08e0f6679cb4a5c96c86a5685f8506165d3190745e17f477416a94450a/bl3-f9fb9f08e0f6679c.h5",
    "bl3-f9fb9f08e0f6679c",
    "bl3-f9fb9f08e0f6679c",
    "year-files/us/305094a4f28987777a645186f82d63e241ac509df152bd91b4eb45c2cdbf8e2f/populace_cps_local_year_2026.h5",
    "prebuilt/us/populace_cps_local/AK",
]
RECORDED_STATE_BASELINES_DIGEST = (
    "2eac5a2b684596c8390ebec8e8838d2043d2741778e422be94e7e4a1ad6e6135"
)
RECORDED_SPM_FIRST_STATE_BASELINE = [
    2026,
    "state/ak",
    "state/ak",
    "a43dfd491b4e819b471e95e162ba91d4afbc4ce84a7de4165166402040bd9595",
    "baselines/us/a43dfd491b4e819b471e95e162ba91d4afbc4ce84a7de4165166402040bd9595/bl3-a43dfd491b4e819b-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39.h5",
    "bl3-a43dfd491b4e819b",
    "bl3-a43dfd491b4e819b-spm-7396bf5f4876c42bb6cba0f9533478098edc0861cc3657bd0d60f88dbb26ac39",
    "year-files/us/52fa02df9d44edafdd94bf984bb1e44d9c03522f0d928252e0465220e06adfbe/populace_cps_local_year_2026.h5",
    "prebuilt/us/populace_cps_local/AK",
]
RECORDED_SPM_STATE_BASELINES_DIGEST = (
    "ed491976ab1293eca5f17f4fca568b881f62e975c3e579b58357a4088fa45b82"
)


def _digest_of(entries: list) -> str:
    return artifact_keys.canonical_digest({"entries": entries})


def _national_rows(plan: PrecomputePlan) -> list[list]:
    return [
        [entry.year, entry.digest, entry.path, entry.filename, entry.folder]
        for entry in plan.year_files
        if entry.subset_code is None
    ]


def _state_rows(plan: PrecomputePlan) -> list[list]:
    return [
        [
            entry.year,
            entry.subset_code,
            entry.region,
            entry.dataset,
            entry.digest,
            entry.path,
            entry.filename,
            entry.folder,
        ]
        for entry in plan.year_files
        if entry.subset_code is not None
    ]


def _group_baselines(plan: PrecomputePlan) -> list[BaselinePlanEntry]:
    return [
        entry for entry in plan.baselines if entry.level == DatasetLevel.STATE_GROUP
    ]


def _state_baselines(plan: PrecomputePlan) -> list[BaselinePlanEntry]:
    return [entry for entry in plan.baselines if entry.level == DatasetLevel.STATE]


def _baseline_rows(plan: PrecomputePlan) -> list[list]:
    return [
        [
            entry.year,
            entry.request["region_group"],
            entry.region,
            entry.digest,
            entry.path,
            entry.simulation_id,
            entry.storage_id,
            entry.year_file_path,
            entry.folder,
        ]
        for entry in _group_baselines(plan)
    ]


def _state_baseline_rows(plan: PrecomputePlan) -> list[list]:
    return [
        [
            entry.year,
            entry.request["region"],
            entry.region,
            entry.digest,
            entry.path,
            entry.simulation_id,
            entry.storage_id,
            entry.year_file_path,
            entry.folder,
        ]
        for entry in _state_baselines(plan)
    ]


@pytest.fixture
def us_inputs(monkeypatch):
    return install_us_prebuilt_inputs(monkeypatch)


@pytest.fixture
def us_plan(us_inputs):
    return precompute.plan_artifacts_impl(BUCKET, "us")


@pytest.fixture
def us_spm_plan(monkeypatch, us_inputs):
    enable_fixed_spm_capability(monkeypatch, us_inputs)
    return precompute.plan_artifacts_impl(BUCKET, "us")


class TestWhatTheUsPlanBuilds:
    """Unchanged from ``main`` before the handlers."""

    def test_the_default_dataset_year_file_for_each_year(self, us_plan):
        national = [entry for entry in us_plan.year_files if entry.subset_code is None]

        assert [(entry.year, entry.dataset) for entry in national] == [
            (year, "populace_cps") for year in PLANNED_YEARS
        ]
        assert [entry.filename for entry in national] == [
            f"populace_cps_year_{year}.h5" for year in PLANNED_YEARS
        ]

    def test_one_baseline_per_year_and_region_group_in_order(self, us_plan):
        group_baselines = _group_baselines(us_plan)

        assert [
            [entry.year, entry.request["region_group"]] for entry in group_baselines
        ] == [[year, group] for year in PLANNED_YEARS for group in US_REGION_GROUPS]
        assert [entry.region for entry in group_baselines] == [
            "region_group/" + "+".join(sorted(group))
            for _year in PLANNED_YEARS
            for group in US_REGION_GROUPS
        ]

    def test_each_years_group_baselines_then_one_per_state(self, us_plan):
        assert [[entry.year, entry.level] for entry in us_plan.baselines] == [
            [year, level]
            for year in PLANNED_YEARS
            for level in [DatasetLevel.STATE_GROUP] * len(US_REGION_GROUPS)
            + [DatasetLevel.STATE] * len(STATE_CODES)
        ]
        assert [
            [entry.year, entry.request["region"]] for entry in _state_baselines(us_plan)
        ] == [
            [year, f"state/{state_code.lower()}"]
            for year in PLANNED_YEARS
            for state_code in STATE_CODES
        ]

    def test_a_state_level_year_file_per_year_and_state(self, us_plan):
        states = [entry for entry in us_plan.year_files if entry.subset_code]

        assert [[entry.year, entry.subset_code] for entry in states] == [
            [year, state_code] for year in PLANNED_YEARS for state_code in STATE_CODES
        ]
        for entry in states:
            assert entry.region == f"state/{entry.subset_code.lower()}"
            assert entry.dataset == "populace_cps_local"
            assert entry.filename == f"populace_cps_local_year_{entry.year}.h5"

    def test_records_the_bundle_version_identity(self, us_plan):
        assert us_plan.receipt == BundleVersionIdentity(
            policyengine_version="4.22.0",
            policyengine_core_version="3.33.3",
            model_version="9.9.9",
            data_version="1.2.3",
            data_artifact_revision="rev-abc",
            default_dataset="populace_cps",
        )


class TestUsPlanNamesWithoutSpm:
    """``yf1`` and ``bl3`` names for a bundle without an SPM capability."""

    def test_national_year_files(self, us_plan):
        assert _national_rows(us_plan) == RECORDED_NATIONAL_ROWS

    def test_every_baseline_identity(self, us_plan):
        rows = _baseline_rows(us_plan)

        assert rows[0] == RECORDED_FIRST_BASELINE
        assert _digest_of(rows) == RECORDED_BASELINES_DIGEST

    def test_every_state_baseline_identity(self, us_plan):
        rows = _state_baseline_rows(us_plan)

        assert rows[:1] == [RECORDED_FIRST_STATE_BASELINE]
        assert _digest_of(rows) == RECORDED_STATE_BASELINES_DIGEST

    def test_every_state_level_year_file_identity(self, us_plan):
        rows = _state_rows(us_plan)

        assert rows[0] == RECORDED_FIRST_STATE
        assert _digest_of(rows) == RECORDED_STATES_DIGEST


class TestUsPlanNamesWithSpm:
    """With an SPM capability, as production's bundle has, every key carries it.

    Each baseline file is named by its simulation ID plus the SPM digest.
    """

    def test_national_year_files(self, us_spm_plan):
        assert _national_rows(us_spm_plan) == RECORDED_SPM_NATIONAL_ROWS

    def test_every_baseline_identity(self, us_spm_plan):
        rows = _baseline_rows(us_spm_plan)

        assert rows[0] == RECORDED_SPM_FIRST_BASELINE
        assert _digest_of(rows) == RECORDED_SPM_BASELINES_DIGEST

    def test_every_state_baseline_identity(self, us_spm_plan):
        rows = _state_baseline_rows(us_spm_plan)

        assert rows[:1] == [RECORDED_SPM_FIRST_STATE_BASELINE]
        assert _digest_of(rows) == RECORDED_SPM_STATE_BASELINES_DIGEST

    def test_every_state_level_year_file_identity(self, us_spm_plan):
        rows = _state_rows(us_spm_plan)

        assert rows[0] == RECORDED_SPM_FIRST_STATE
        assert _digest_of(rows) == RECORDED_SPM_STATES_DIGEST


class TestTheYearsPlannedBefore:
    """The digests recorded when the plan held only 2026, 2027 and 2025.

    Their files keep their names, so a deployment finds them stored and
    calculates only 2028 and 2029.
    """

    @pytest.mark.parametrize(
        ("plan_fixture", "rows_of", "recorded_digest"),
        [
            pytest.param(
                "us_plan",
                _state_rows,
                "831e5d6d2d23002da88592cc25d6fa5b25c0e4e3530864ead465cd3726d80afe",
                id="state-year-files",
            ),
            pytest.param(
                "us_plan",
                _baseline_rows,
                "bc9b3c4b4977c94278279f5f427567d1c3e63ee6556dd45623451fa7c5ef5226",
                id="baselines",
            ),
            pytest.param(
                "us_plan",
                _state_baseline_rows,
                "c338fcb9da8f31aa0211ac0f2fe26985a916dc3905e56268c2eb8bfe707824be",
                id="state-baselines",
            ),
            pytest.param(
                "us_spm_plan",
                _state_rows,
                "0f0ad34015581add61ba29f23bd9b1c5931ddebcc55719d7306870e5dc10ca4b",
                id="spm-state-year-files",
            ),
            pytest.param(
                "us_spm_plan",
                _baseline_rows,
                "2ef72355d2fcd515135bbd078a66574d55a4cd2a38555584fd12ecaa7c2f64c6",
                id="spm-baselines",
            ),
            pytest.param(
                "us_spm_plan",
                _state_baseline_rows,
                "b19a1a1f822c0a6fc454e09a6437116edc0e1588b215ace97c29b4fd5bd79cb1",
                id="spm-state-baselines",
            ),
        ],
    )
    def test_keep_their_identities(
        self, request, plan_fixture, rows_of, recorded_digest
    ):
        plan = request.getfixturevalue(plan_fixture)
        rows = [row for row in rows_of(plan) if row[0] in YEARS_PLANNED_BEFORE]

        assert _digest_of(rows) == recorded_digest


class TestUsWorkSelection:
    """Which plan entries a run computes, from the store's presence checks."""

    @pytest.fixture
    def plan_with_some_objects_stored(self, us_inputs):
        first_plan = precompute.plan_artifacts_impl(BUCKET, "us")
        first_state = next(
            entry for entry in first_plan.year_files if entry.subset_code
        )
        stored_paths = [
            first_plan.year_files[0].path,
            first_plan.baselines[0].path,
            first_state.path,
        ]
        us_inputs.gcs_client.objects.update(dict.fromkeys(stored_paths, b"stored"))
        return precompute.plan_artifacts_impl(BUCKET, "us")

    def test_an_empty_store_selects_every_entry(self, us_plan):
        work = precompute.select_work(us_plan, force=False)

        assert len([entry for entry in work.year_files if not entry.subset_code]) == 5
        assert len(_group_baselines(us_plan)) == 100
        assert len(_state_baselines(us_plan)) == 255
        assert work.baselines == us_plan.baselines
        assert len([entry for entry in work.year_files if entry.subset_code]) == 255

    def test_stored_objects_are_not_selected(self, plan_with_some_objects_stored):
        plan = plan_with_some_objects_stored
        work = precompute.select_work(plan, force=False)
        stored = [entry for entry in plan.year_files if entry.exists]

        assert [(entry.year, entry.subset_code) for entry in stored] == [
            (2026, None),
            (2026, "AK"),
        ]
        assert [
            entry.year for entry in work.year_files if entry.subset_code is None
        ] == [2027, 2025, 2028, 2029]
        assert work.baselines == plan.baselines[1:]
        assert len([entry for entry in work.year_files if entry.subset_code]) == 254

    def test_force_selects_stored_objects_too(self, plan_with_some_objects_stored):
        plan = plan_with_some_objects_stored
        work = precompute.select_work(plan, force=True)

        assert work.year_files == plan.year_files
        assert work.baselines == plan.baselines


class TestKeysAndStorePaths:
    """Key schema labels and the store layout every path follows."""

    def test_key_schema_labels(self):
        assert artifact_keys.YEAR_FILE_KEY_SCHEMA == "yf1"
        assert artifact_keys.BASELINE_KEY_SCHEMA == "bl3"
        assert artifact_keys.SOURCE_FILE_KEY_SCHEMA == "sf1"
        assert precompute.MANIFEST_SCHEMA == "mf2"

    def test_artifact_store_paths(self):
        assert (
            artifact_keys.year_file_artifact_path(
                "US", "y" * 64, "populace_cps_year_2026.h5"
            )
            == f"year-files/us/{'y' * 64}/populace_cps_year_2026.h5"
        )
        assert (
            artifact_keys.baseline_artifact_path("US", "b" * 64, "bl3-0123456789abcdef")
            == f"baselines/us/{'b' * 64}/bl3-0123456789abcdef.h5"
        )
        assert (
            artifact_keys.source_file_artifact_path("UK", "s" * 64, "dense.h5")
            == f"sources/uk/{'s' * 64}/dense.h5"
        )

    def test_manifest_and_deployed_marker_paths(self):
        assert artifact_keys.manifest_path("m" * 64) == f"manifests/{'m' * 64}.json"
        assert artifact_keys.deployed_marker_path("prod") == "deployed/prod.json"
        assert artifact_keys.deployed_marker_path("beta") == "deployed/beta.json"
