"""The UK national year files: built, planned, keyed and read as the US ones are.

The UK national level owns one year file per precompute year: the whole
default dataset's (``microcosm_uk_2024_25`` in production, ``enhanced_frs``
in these fixtures). UK-wide runs, groups of nations and the four nations all
read it. It goes through the same shared machinery as the US national year
file: the same writer (``ensure_datasets`` in the image data folder, beside
the source file), the same planning, keys and upload, and the same image
lookup. Only .py's reuse check differs by country: a UK year file is reused
only when it records the data year its tables were projected from.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
from fixtures.us_prebuilt_inputs import (
    enable_fixed_spm_capability,
    install_us_prebuilt_inputs,
)
from policyengine.core.scoping_strategy import RegionGroupStrategy, RowFilterStrategy
from policyengine_simulation_executor import artifact_keys, precompute
from policyengine_simulation_executor import simulation_runtime as runtime
from policyengine_simulation_executor.prebuilt_cache import (
    levels,
    levels_uk,
    state_datasets,
)
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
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
UK_FOLDER = "prebuilt/uk/enhanced_frs/all"
# The UK years decided on 2026-12-09, 2026 first, and 2029 added on
# 2026-12-18.
YEARS = (2026, 2027, 2028, 2029)
BUCKET = "bucket-uk"


@pytest.fixture
def inputs(monkeypatch):
    prebuilt_inputs = install_us_prebuilt_inputs(monkeypatch)
    # .py's release manifest certifies the UK default dataset, as it does
    # the US one.
    prebuilt_inputs.identity.release_datasets[UK_DATASET] = SimpleNamespace(
        sha256="5eed0000" * 8
    )
    return prebuilt_inputs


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


@pytest.fixture
def uk_default():
    return DatasetSelection(
        UK_DATASET, "hf://org/uk-repo/enhanced_frs.h5", is_default=True
    )


def _national_target(year: int = 2026) -> YearFileTarget:
    return YearFileTarget(
        country=UK,
        level=DatasetLevel.NATIONAL,
        dataset=UK_DATASET,
        year=year,
        subset=None,
        folder=UK_FOLDER,
    )


def _run(region: RegionResolution, dataset: DatasetSelection, year: int = 2026):
    return RunScope(country=UK, year=year, region=region, dataset=dataset)


def _nation(code: str, region_value: str) -> RegionResolution:
    return RegionResolution(
        code=code,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value=region_value
        ),
    )


def _group_of_nations() -> RegionResolution:
    return RegionResolution(
        code="region_group/country/england+country/wales",
        scoping_strategy=RegionGroupStrategy(
            members=[
                RowFilterStrategy(variable_name="region", variable_value="ENGLAND"),
                RowFilterStrategy(variable_name="region", variable_value="WALES"),
            ]
        ),
    )


def _uk_part() -> RegionResolution:
    """Return a part of a UK-wide run: a group of constituencies."""
    return RegionResolution(
        code="region_group/constituency/E14001063+constituency/E14001064",
        scoping_strategy=RegionGroupStrategy(
            members=[
                RowFilterStrategy(
                    variable_name="constituency_code_oa", variable_value=code
                )
                for code in ("E14001063", "E14001064")
            ]
        ),
    )


# policyengine-uk's record that a table's savings interest excludes ISA
# interest, which .py writes as JSON beside each set of tables a UK year file
# holds (``ISA_INCOME_CONTRACT_FILE_KEY`` and
# ``DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY`` in .py's UK ``datasets``).
_ADDITIVE_ISA_INCOME_RECORD = {
    "version": 1,
    "representation": "additive",
    "projection": "additive",
}


def _write_uk_year_file(
    path: Path,
    *,
    records_data_year: bool,
    records_isa_income: bool = True,
    holds_data_year_tables: bool = False,
    records_data_year_isa_income: bool = True,
) -> None:
    """Write an HDF file like .py's UK year file.

    It records, or leaves out, its data year and the ISA income record of its
    tables; with ``holds_data_year_tables`` it also holds the data year's
    tables and, unless left out, their ISA income record.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    record = pd.Series([json.dumps(_ADDITIVE_ISA_INCOME_RECORD, sort_keys=True)])
    with pd.HDFStore(path, mode="w") as store:
        store.put("household", pd.DataFrame({"household_id": [1, 2]}))
        if records_data_year:
            store.put("data_year", pd.Series([2023]))
        if records_isa_income:
            store.put("policyengine_uk_isa_income_contract", record)
        if holds_data_year_tables:
            store.put("data_year_person", pd.DataFrame({"person_id": [1, 2]}))
            if records_data_year_isa_income:
                store.put("policyengine_uk_data_year_isa_income_contract", record)


class TestUkSettings:
    def test_the_uk_builds_national_year_files_for_its_years(self):
        prebuilt = levels.prebuilt_for(UK)

        assert prebuilt.years == YEARS
        # The local-area level's dense year files: test_prebuilt_uk_local_area.
        assert prebuilt.year_file_levels == (
            DatasetLevel.NATIONAL,
            DatasetLevel.LOCAL_AREA,
        )
        assert prebuilt.baseline_levels == (
            DatasetLevel.NATIONAL,
            DatasetLevel.LOCAL_AREA,
        )

    @pytest.mark.usefixtures("inputs")
    def test_the_national_level_owns_the_default_datasets_year_file(self):
        handler = levels.handler_for(UK, DatasetLevel.NATIONAL)

        assert handler.year_file_targets(2027) == [_national_target(2027)]
        # The UK-wide baseline is pinned in test_prebuilt_uk_baseline; it reads
        # this year file.
        assert [target.year_file for target in handler.baseline_targets(2027)] == [
            _national_target(2027)
        ]
        assert handler.source_file_targets() == []

    @pytest.mark.usefixtures("inputs")
    def test_nations_own_no_files(self):
        # Nation runs read the national year file.
        handler = levels.handler_for(UK, DatasetLevel.NATION)

        assert handler.year_file_targets(2026) == []
        assert handler.baseline_targets(2026) == []
        assert handler.source_file_targets() == []
        with pytest.raises(ValueError, match="no year files"):
            handler.write_year_files(2026, [_national_target()], Path("unused"))


class TestWritingUkNationalYearFiles:
    def test_each_year_file_is_prepared_in_the_data_folder_as_the_us_ones_are(
        self, uk_module, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        calls = []

        def ensure_datasets(**keyword_arguments):
            calls.append(keyword_arguments)
            (tmp_path / "enhanced_frs_year_2026.h5").write_bytes(b"year file")

        uk_module.ensure_datasets = ensure_datasets
        target = _national_target()
        handler = levels.handler_for(UK, DatasetLevel.NATIONAL)
        assert handler.year_file_targets(2026) == [target]

        written = handler.write_year_files(2026, [target], tmp_path / "work")

        assert calls == [
            {"datasets": [UK_DATASET], "years": [2026], "data_folder": str(tmp_path)}
        ]
        assert written == {target: tmp_path / "enhanced_frs_year_2026.h5"}

    def test_a_missing_year_file_fails(self, uk_module, tmp_path, monkeypatch):
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        uk_module.ensure_datasets = lambda **_keyword_arguments: None
        handler = levels.handler_for(UK, DatasetLevel.NATIONAL)
        assert handler.year_file_targets(2026) == [_national_target()]

        with pytest.raises(RuntimeError, match="no file"):
            handler.write_year_files(2026, [_national_target()], tmp_path / "work")

    def test_a_target_of_another_country_is_refused(self, uk_module, tmp_path):
        uk_module.ensure_datasets = lambda **_keyword_arguments: None
        us_target = YearFileTarget(
            country="us",
            level=DatasetLevel.NATIONAL,
            dataset="populace_cps",
            year=2026,
            subset=None,
            folder="prebuilt/us/populace_cps/all",
        )

        with pytest.raises(ValueError, match="national year file of uk"):
            levels.handler_for(UK, DatasetLevel.NATIONAL).write_year_files(
                2026, [us_target], tmp_path / "work"
            )

    def test_a_target_of_another_level_is_refused(self, uk_module, tmp_path):
        uk_module.ensure_datasets = lambda **_keyword_arguments: None
        nation_target = YearFileTarget(
            country=UK,
            level=DatasetLevel.NATION,
            dataset=UK_DATASET,
            year=2026,
            subset=None,
            folder=UK_FOLDER,
        )

        with pytest.raises(ValueError, match="whole-dataset national"):
            levels.handler_for(UK, DatasetLevel.NATIONAL).write_year_files(
                2026, [nation_target], tmp_path / "work"
            )


@pytest.fixture
def uk_data_folder(inputs, tmp_path, monkeypatch):
    """Return a data folder holding the UK national 2026 year file.

    The reuse check is replaced, so these tests control what it answers.
    """
    national = tmp_path / "prebuilt" / "uk" / UK_DATASET / "all"
    national.mkdir(parents=True)
    (national / "enhanced_frs_year_2026.h5").write_bytes(b"year file")
    reuse_checks = SimpleNamespace(problem=None, checked=[])

    def reuse_problem(path, dataset):
        reuse_checks.checked.append((Path(path), dataset))
        if isinstance(reuse_checks.problem, Exception):
            raise reuse_checks.problem
        return reuse_checks.problem

    # raising=False: the name is looked up when the lookup runs.
    monkeypatch.setattr(
        levels_uk, "uk_year_file_reuse_problem", reuse_problem, raising=False
    )
    return SimpleNamespace(
        root=str(tmp_path), national=national, reuse_checks=reuse_checks
    )


class TestReadingThePrebuiltUkNationalYearFile:
    def test_a_uk_wide_run_reads_the_prebuilt_national_folder(
        self, uk_data_folder, uk_default
    ):
        found = levels.prebuilt_dataset_folder(
            _run(RegionResolution(code=UK), uk_default), uk_data_folder.root
        )

        assert found is not None
        assert found.folder == str(uk_data_folder.national)
        assert found.dataset_source is None
        assert uk_data_folder.reuse_checks.checked == [
            (uk_data_folder.national / "enhanced_frs_year_2026.h5", UK_DATASET)
        ]

    def test_nation_and_group_runs_read_the_same_folder(
        self, uk_data_folder, uk_default
    ):
        for region in (
            _nation("country/wales", "WALES"),
            _nation("country/scotland", "SCOTLAND"),
            _group_of_nations(),
        ):
            found = levels.prebuilt_dataset_folder(
                _run(region, uk_default), uk_data_folder.root
            )

            assert found is not None, region.code
            assert found.folder == str(uk_data_folder.national)
            assert found.dataset_source is None

    def test_a_uk_part_reads_the_national_folder_and_reports_no_source(
        self, uk_data_folder, uk_default
    ):
        # A part's level serves both UK datasets; on the default dataset the
        # run reports no dataset source, as every run of that dataset does.
        found = levels.prebuilt_dataset_folder(
            _run(_uk_part(), uk_default), uk_data_folder.root
        )

        assert found is not None
        assert found.folder == str(uk_data_folder.national)
        assert found.dataset_source is None

    def test_a_year_without_a_prebuilt_file_reads_nothing_prebuilt(
        self, uk_data_folder, uk_default
    ):
        assert (
            levels.prebuilt_dataset_folder(
                _run(RegionResolution(code=UK), uk_default, year=2030),
                uk_data_folder.root,
            )
            is None
        )

    @pytest.mark.parametrize(
        "problem", ["records no data year", ImportError("moved helper")]
    )
    def test_a_file_that_fails_the_uk_reuse_check_is_not_read(
        self, uk_data_folder, uk_default, problem
    ):
        uk_data_folder.reuse_checks.problem = problem

        assert (
            levels.prebuilt_dataset_folder(
                _run(RegionResolution(code=UK), uk_default), uk_data_folder.root
            )
            is None
        )

    def test_a_local_area_run_does_not_read_the_national_folder(
        self, uk_data_folder, monkeypatch
    ):
        # A local-area run reads its own dataset's year file, in that
        # dataset's folder, so a data folder holding only the national file
        # gives it nothing prebuilt.
        from policyengine_simulation_executor import uk_local_authority_metadata

        monkeypatch.setattr(
            uk_local_authority_metadata,
            "routed_uk_area_dataset_name",
            lambda: "microcosm_dense",
        )
        dense = DatasetSelection("microcosm_dense", "hf://dense", is_default=False)

        assert (
            levels.prebuilt_dataset_folder(
                _run(RegionResolution(code=UK), dense), uk_data_folder.root
            )
            is None
        )


def _uk_reuse_check():
    reuse_check = getattr(state_datasets, "uk_year_file_reuse_problem", None)
    assert reuse_check is not None, "state_datasets has no UK reuse check"
    return reuse_check


@pytest.mark.usefixtures("inputs")
def test_an_unreadable_uk_year_file_is_not_read(tmp_path, uk_default):
    # .py's UK check raises on a file it cannot open; the lookup then
    # prepares the dataset as before instead of failing the request.
    national = tmp_path / "prebuilt" / "uk" / UK_DATASET / "all"
    national.mkdir(parents=True)
    (national / "enhanced_frs_year_2026.h5").write_bytes(b"not an HDF file")

    assert (
        levels.prebuilt_dataset_folder(
            _run(RegionResolution(code=UK), uk_default), str(tmp_path)
        )
        is None
    )


class TestUkReuseCheck:
    def test_a_year_file_that_records_its_data_year_and_isa_income_is_reused(
        self, tmp_path
    ):
        year_file = tmp_path / "enhanced_frs_year_2026.h5"
        _write_uk_year_file(year_file, records_data_year=True)

        assert _uk_reuse_check()(year_file, UK_DATASET) is None

    def test_a_year_file_holding_both_years_records_is_reused(self, tmp_path):
        year_file = tmp_path / "enhanced_frs_year_2026.h5"
        _write_uk_year_file(
            year_file, records_data_year=True, holds_data_year_tables=True
        )

        assert _uk_reuse_check()(year_file, UK_DATASET) is None

    def test_a_year_file_without_its_tables_isa_income_record_is_not(self, tmp_path):
        # From the .py release 2.3 · 3 pins, ensure_datasets rebuilds a UK
        # year file without it, and load_datasets refuses one.
        year_file = tmp_path / "enhanced_frs_year_2026.h5"
        _write_uk_year_file(year_file, records_data_year=True, records_isa_income=False)

        problem = _uk_reuse_check()(year_file, UK_DATASET)

        assert problem is not None
        assert "ISA income" in problem
        assert "2026" in problem

    def test_a_year_file_without_its_data_year_tables_isa_income_record_is_not(
        self, tmp_path
    ):
        year_file = tmp_path / "enhanced_frs_year_2026.h5"
        _write_uk_year_file(
            year_file,
            records_data_year=True,
            holds_data_year_tables=True,
            records_data_year_isa_income=False,
        )

        problem = _uk_reuse_check()(year_file, UK_DATASET)

        assert problem is not None
        assert "ISA income" in problem
        assert "2023" in problem

    def test_a_year_file_without_its_data_year_is_not(self, tmp_path):
        year_file = tmp_path / "enhanced_frs_year_2026.h5"
        _write_uk_year_file(year_file, records_data_year=False)

        problem = _uk_reuse_check()(year_file, UK_DATASET)

        assert problem is not None
        assert "data year" in problem


class TestUkNationalIdentity:
    def test_the_uk_year_file_names_the_uk_package_and_carries_no_spm(
        self, inputs, monkeypatch
    ):
        # The US capability is on, so a US identity would carry a selection;
        # the UK passes no capability, so its identity carries none.
        enable_fixed_spm_capability(monkeypatch, inputs)

        payload = artifact_keys.year_file_identity(_national_target()).payload()

        assert payload["country"] == UK
        assert payload["dataset"] == UK_DATASET
        assert payload["subset"] is None
        assert payload["spm"] is None
        assert payload["packages"] == {
            "policyengine": "4.22.0",
            "policyengine-core": "3.33.3",
            "policyengine-uk": "2.0.0",
        }


@pytest.mark.usefixtures("no_area_routing")
class TestUkPlan:
    def test_the_uk_plan_lists_one_national_year_file_per_year(self, inputs):
        plan = precompute.plan_artifacts_impl(BUCKET, UK)

        assert plan.country == UK
        assert [
            (entry.year, entry.level, entry.dataset, entry.subset_code, entry.region)
            for entry in plan.year_files
        ] == [(year, DatasetLevel.NATIONAL, UK_DATASET, None, None) for year in YEARS]
        for entry in plan.year_files:
            identity = artifact_keys.year_file_identity(_national_target(entry.year))
            assert entry.folder == UK_FOLDER
            assert entry.filename == f"enhanced_frs_year_{entry.year}.h5"
            assert entry.digest == identity.digest
            assert entry.path == (
                f"year-files/uk/{identity.digest}/enhanced_frs_year_{entry.year}.h5"
            )
            assert entry.exists is False
        # The UK-wide baselines in the plan are pinned in test_prebuilt_uk_baseline.
        assert plan.source_files == []
        assert plan.receipt.default_dataset == UK_DATASET
        assert plan.receipt.model_version == "2.0.0"

    def test_a_planned_uk_year_file_is_built_and_uploaded_under_its_key(
        self, inputs, uk_module, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))

        def ensure_datasets(**keyword_arguments):
            (year,) = keyword_arguments["years"]
            (tmp_path / f"enhanced_frs_year_{year}.h5").write_bytes(b"uk year file")

        uk_module.ensure_datasets = ensure_datasets
        plan = precompute.plan_artifacts_impl(BUCKET, UK)
        entries = [entry for entry in plan.year_files if entry.year == 2027]
        assert len(entries) == 1
        (entry,) = entries

        (result,) = build_year_files_impl(
            BUCKET, 2027, [entry], work_folder=tmp_path / "work"
        )

        assert result.uploaded is True
        assert result.path == entry.path
        assert inputs.gcs_client.objects[entry.path] == b"uk year file"
