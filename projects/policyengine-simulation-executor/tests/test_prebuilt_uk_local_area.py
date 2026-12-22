"""The UK dense year files: built, planned, keyed and read as the national ones are.

The UK local-area level owns one year file per precompute year: the whole
dataset the bundle routes constituency and local-authority regions to
(``microcosm_uk_2024_25_dense``). Local-area breakdowns, UK-wide or for one
nation, and single constituency and local-authority runs all read it. It goes
through the same shared machinery as the US and UK national year files: the
same writer (``ensure_datasets`` in the image data folder), the same planning,
keys and upload, and the same image lookup with .py's UK reuse check. Two
things differ: the image holds no copy of the dense source file, so
``ensure_datasets`` downloads it before writing each year file; and a run that
reads the prebuilt file reports ``baked_local_area`` as its dataset source.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fixtures.us_prebuilt_inputs import install_us_prebuilt_inputs
from policyengine.core.scoping_strategy import RegionGroupStrategy, RowFilterStrategy
from policyengine_simulation_executor import (
    artifact_keys,
    precompute,
    uk_local_authority_metadata,
)
from policyengine_simulation_executor import simulation_runtime as runtime
from policyengine_simulation_executor.prebuilt_cache import levels, levels_uk
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    PrebuiltFolder,
    RunScope,
    YearFileTarget,
)
from policyengine_simulation_executor.precompute_datasets import (
    build_year_files_impl,
)
from policyengine_simulation_executor.region_resolution import RegionResolution
from policyengine_simulation_executor.simulation_runtime import DatasetSelection

UK = "uk"
UK_DATASET = "enhanced_frs"
LOCAL_AREA_DATASET = "microcosm_uk_2024_25_dense"
LOCAL_AREA_FOLDER = "prebuilt/uk/microcosm_uk_2024_25_dense/all"
LOCAL_AREA_SHA256 = "de75e000" * 8
# The UK years decided on 2026-12-09 (2.2 · 1), 2026 first, and 2029 added on
# 2026-12-18.
YEARS = (2026, 2027, 2028, 2029)
BUCKET = "bucket-uk"


@pytest.fixture
def inputs(monkeypatch):
    prebuilt_inputs = install_us_prebuilt_inputs(monkeypatch)
    # .py's release manifest certifies both UK datasets, and the bundle names
    # the dense one beside the default.
    prebuilt_inputs.identity.release_datasets[UK_DATASET] = SimpleNamespace(
        sha256="5eed0000" * 8
    )
    prebuilt_inputs.identity.release_datasets[LOCAL_AREA_DATASET] = SimpleNamespace(
        sha256=LOCAL_AREA_SHA256
    )
    prebuilt_inputs.uk_bundle.dataset_uris[LOCAL_AREA_DATASET] = (
        "hf://org/uk-repo/microcosm_uk_2024_25_dense.h5@rev-dense"
    )
    return prebuilt_inputs


@pytest.fixture
def area_routing(monkeypatch):
    """Route UK area regions to the dense dataset; set ``routed_to`` to change it.

    ``routed_to`` None means the bundle routes area regions to no dataset,
    which the routing helper reports with a ``ValueError``.
    """
    routing = SimpleNamespace(routed_to=LOCAL_AREA_DATASET)

    def routed_uk_area_dataset_name() -> str:
        if routing.routed_to is None:
            msg = "The UK bundle routes constituency regions to no certified dataset"
            raise ValueError(msg)
        return routing.routed_to

    monkeypatch.setattr(
        uk_local_authority_metadata,
        "routed_uk_area_dataset_name",
        routed_uk_area_dataset_name,
    )
    return routing


@pytest.fixture
def uk_module(inputs, monkeypatch):
    """Return a stand-in UK country module, used for ``uk`` (the US one otherwise)."""
    module = SimpleNamespace()
    monkeypatch.setattr(
        runtime,
        "_country_module",
        lambda country: module if country.lower() == UK else inputs.us_module,
    )
    return module


def _dense_target(year: int = 2026) -> YearFileTarget:
    return YearFileTarget(
        country=UK,
        level=DatasetLevel.LOCAL_AREA,
        dataset=LOCAL_AREA_DATASET,
        year=year,
        subset=None,
        folder=LOCAL_AREA_FOLDER,
    )


def _national_target(year: int = 2026) -> YearFileTarget:
    return YearFileTarget(
        country=UK,
        level=DatasetLevel.NATIONAL,
        dataset=UK_DATASET,
        year=year,
        subset=None,
        folder="prebuilt/uk/enhanced_frs/all",
    )


def _dense_selection() -> DatasetSelection:
    return DatasetSelection(
        LOCAL_AREA_DATASET,
        "hf://org/uk-repo/microcosm_uk_2024_25_dense.h5@rev-dense",
        is_default=False,
    )


def _run(region: RegionResolution, year: int = 2026) -> RunScope:
    return RunScope(country=UK, year=year, region=region, dataset=_dense_selection())


def _local_area_handler():
    return levels.handler_for(UK, DatasetLevel.LOCAL_AREA)


class TestUkLocalAreaSettings:
    def test_the_uk_builds_dense_year_files_beside_the_national_ones(self):
        prebuilt = levels.prebuilt_for(UK)

        assert prebuilt.years == YEARS
        assert prebuilt.year_file_levels == (
            DatasetLevel.NATIONAL,
            DatasetLevel.LOCAL_AREA,
        )

    @pytest.mark.usefixtures("inputs", "area_routing")
    def test_the_local_area_level_owns_the_routed_datasets_year_file(self):
        handler = _local_area_handler()

        assert handler.year_file_targets(2027) == [_dense_target(2027)]
        # The UK-wide breakdown baseline on it is pinned in test_prebuilt_levels
        # and test_prebuilt_plan.
        assert [target.year_file for target in handler.baseline_targets(2027)] == [
            _dense_target(2027)
        ]
        # The image holds no copy of the dense source file (2.2 · 1's decision).
        assert handler.source_file_targets() == []

    @pytest.mark.usefixtures("inputs")
    @pytest.mark.parametrize(
        "routed_to",
        [
            pytest.param(None, id="no-dataset"),
            # As a bundle that sends US states back to the default dataset
            # gets no state files.
            pytest.param(UK_DATASET, id="the-default-dataset"),
        ],
    )
    def test_a_bundle_that_routes_area_regions_to_no_other_dataset_gets_no_dense_files(
        self, area_routing, routed_to
    ):
        area_routing.routed_to = routed_to

        assert _local_area_handler().year_file_targets(2026) == []

    @pytest.mark.usefixtures("inputs")
    def test_a_routed_dataset_the_bundle_does_not_list_fails_the_plan(
        self, area_routing
    ):
        # As a US state routed to an unlisted dataset does: the plan stops
        # rather than leaving local-area runs without their year files.
        area_routing.routed_to = "microcosm_not_in_the_bundle"

        with pytest.raises(ValueError, match="Unsupported dataset"):
            _local_area_handler().year_file_targets(2026)


@pytest.mark.usefixtures("area_routing")
class TestWritingDenseYearFiles:
    def test_each_dense_year_file_is_prepared_as_the_national_ones_are(
        self, uk_module, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        calls = []

        def ensure_datasets(**keyword_arguments):
            calls.append(keyword_arguments)
            (tmp_path / "microcosm_uk_2024_25_dense_year_2026.h5").write_bytes(
                b"dense year file"
            )

        uk_module.ensure_datasets = ensure_datasets
        target = _dense_target()
        handler = _local_area_handler()
        assert handler.year_file_targets(2026) == [target]

        written = handler.write_year_files(2026, [target], tmp_path / "work")

        assert calls == [
            {
                "datasets": [LOCAL_AREA_DATASET],
                "years": [2026],
                "data_folder": str(tmp_path),
            }
        ]
        assert written == {target: tmp_path / "microcosm_uk_2024_25_dense_year_2026.h5"}

    def test_a_national_target_is_refused(self, uk_module, tmp_path):
        uk_module.ensure_datasets = lambda **_keyword_arguments: None

        with pytest.raises(ValueError, match="whole-dataset local_area year file"):
            _local_area_handler().write_year_files(
                2026, [_national_target()], tmp_path / "work"
            )


@pytest.fixture
def dense_data_folder(inputs, area_routing, tmp_path, monkeypatch):
    """Return a data folder holding the dense 2026 year file.

    The reuse check is replaced, so these tests control what it answers.
    """
    dense = tmp_path / "prebuilt" / "uk" / LOCAL_AREA_DATASET / "all"
    dense.mkdir(parents=True)
    (dense / "microcosm_uk_2024_25_dense_year_2026.h5").write_bytes(b"year file")
    reuse_checks = SimpleNamespace(checked=[])

    def reuse_problem(path, dataset):
        reuse_checks.checked.append((Path(path), dataset))

    # raising=False: the name is looked up when the lookup runs.
    monkeypatch.setattr(
        levels_uk, "uk_year_file_reuse_problem", reuse_problem, raising=False
    )
    return SimpleNamespace(root=str(tmp_path), dense=dense, reuse_checks=reuse_checks)


class TestReadingThePrebuiltDenseYearFile:
    @pytest.mark.parametrize(
        "region",
        [
            pytest.param(RegionResolution(code=UK), id="uk-wide-breakdown"),
            pytest.param(
                RegionResolution(
                    code="country/wales",
                    scoping_strategy=RowFilterStrategy(
                        variable_name="region", variable_value="WALES"
                    ),
                ),
                id="wales-breakdown",
            ),
            pytest.param(
                RegionResolution(
                    code="constituency/E14001063",
                    dataset_reference=LOCAL_AREA_DATASET,
                    scoping_strategy=RowFilterStrategy(
                        variable_name="constituency_code_oa",
                        variable_value="E14001063",
                    ),
                ),
                id="one-constituency",
            ),
            pytest.param(
                RegionResolution(
                    code="region_group/constituency/E14001063+constituency/E14001064",
                    scoping_strategy=RegionGroupStrategy(
                        members=[
                            RowFilterStrategy(
                                variable_name="constituency_code_oa",
                                variable_value=code,
                            )
                            for code in ("E14001063", "E14001064")
                        ]
                    ),
                ),
                id="uk-part",
            ),
        ],
    )
    def test_a_local_area_run_reads_the_dense_folder_and_reports_it(
        self, dense_data_folder, region
    ):
        found = levels.prebuilt_dataset_folder(_run(region), dense_data_folder.root)

        assert found == PrebuiltFolder(
            folder=str(dense_data_folder.dense), dataset_source="baked_local_area"
        )
        assert dense_data_folder.reuse_checks.checked == [
            (
                dense_data_folder.dense / "microcosm_uk_2024_25_dense_year_2026.h5",
                LOCAL_AREA_DATASET,
            )
        ]

    def test_a_year_without_a_dense_file_reads_nothing_prebuilt(
        self, dense_data_folder
    ):
        # Years outside the precompute keep today's behaviour: the run
        # prepares the dense dataset itself.
        assert (
            levels.prebuilt_dataset_folder(
                _run(RegionResolution(code=UK), year=2030), dense_data_folder.root
            )
            is None
        )


@pytest.mark.usefixtures("area_routing")
class TestUkPlanWithDenseYearFiles:
    def test_the_uk_plan_lists_the_dense_year_file_after_the_national_one_each_year(
        self, inputs
    ):
        plan = precompute.plan_artifacts_impl(BUCKET, UK)

        assert [
            (entry.year, entry.level, entry.dataset, entry.subset_code, entry.region)
            for entry in plan.year_files
        ] == [
            (year, level, dataset, None, None)
            for year in YEARS
            for level, dataset in (
                (DatasetLevel.NATIONAL, UK_DATASET),
                (DatasetLevel.LOCAL_AREA, LOCAL_AREA_DATASET),
            )
        ]
        dense_entries = [
            entry for entry in plan.year_files if entry.level == DatasetLevel.LOCAL_AREA
        ]
        for entry in dense_entries:
            identity = artifact_keys.year_file_identity(_dense_target(entry.year))
            assert identity.payload()["dataset_sha256"] == LOCAL_AREA_SHA256
            assert entry.folder == LOCAL_AREA_FOLDER
            assert entry.filename == (
                f"microcosm_uk_2024_25_dense_year_{entry.year}.h5"
            )
            assert entry.digest == identity.digest
            assert entry.path == (
                f"year-files/uk/{identity.digest}/"
                f"microcosm_uk_2024_25_dense_year_{entry.year}.h5"
            )
            assert entry.exists is False
        # Each UK-wide baseline (test_prebuilt_uk_baseline) reads its year's
        # national file, and each UK-wide breakdown baseline (test_prebuilt_plan)
        # its year's dense file.
        year_file_paths = {
            (entry.year, entry.level): entry.path for entry in plan.year_files
        }
        assert [
            (baseline.year, baseline.level, baseline.year_file_path)
            for baseline in plan.baselines
        ] == [
            (year, level, year_file_paths[(year, level)])
            for year in YEARS
            for level in (DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA)
        ]
        assert plan.source_files == []

    def test_a_planned_dense_year_file_is_built_and_uploaded_under_its_key(
        self, inputs, uk_module, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))

        def ensure_datasets(**keyword_arguments):
            (dataset,) = keyword_arguments["datasets"]
            (year,) = keyword_arguments["years"]
            (tmp_path / f"{dataset}_year_{year}.h5").write_bytes(b"dense year file")

        uk_module.ensure_datasets = ensure_datasets
        plan = precompute.plan_artifacts_impl(BUCKET, UK)
        entries = [
            entry
            for entry in plan.year_files
            if entry.year == 2027 and entry.level == DatasetLevel.LOCAL_AREA
        ]
        assert len(entries) == 1
        (entry,) = entries

        (result,) = build_year_files_impl(
            BUCKET, 2027, [entry], work_folder=tmp_path / "work"
        )

        assert result.uploaded is True
        assert result.path == entry.path
        assert inputs.gcs_client.objects[entry.path] == b"dense year file"
