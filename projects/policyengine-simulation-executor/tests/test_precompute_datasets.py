"""Tests for building the precompute's year files through the level handlers."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fixtures.us_prebuilt_inputs import (
    RecordingGcsClient,
    install_us_prebuilt_inputs,
)
from policyengine_simulation_executor import artifact_keys, precompute
from policyengine_simulation_executor.prebuilt_cache import levels_us
from policyengine_simulation_executor.precompute_models import YearFilePlanEntry


def _entry_for(identity, target):
    return YearFilePlanEntry(
        country="us",
        level=target.level,
        year=target.year,
        dataset=target.dataset,
        region=None if target.subset is None else target.subset.region,
        subset_code=None if target.subset is None else target.subset.code,
        digest=identity.digest,
        path=identity.store_path,
        filename=identity.filename,
        folder=identity.folder,
        exists=False,
    )


class TestBuildingAWholeDatasetYearFile:
    @pytest.fixture
    def national_build(self, monkeypatch, tmp_path):
        inputs = install_us_prebuilt_inputs(monkeypatch)
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        state = SimpleNamespace(ensure_calls=[], write_file=True, inputs=inputs)

        def ensure_datasets(*, datasets, years, data_folder):
            state.ensure_calls.append((datasets, years, data_folder))
            if state.write_file:
                (tmp_path / "populace_cps_year_2026.h5").write_bytes(b"h5-bytes")

        inputs.us_module.ensure_datasets = ensure_datasets
        target = levels_us.national_year_file(2026)
        state.entry = _entry_for(artifact_keys.year_file_identity(target), target)
        state.folder = tmp_path
        return state

    def test_builds_and_uploads_under_the_planned_key(self, national_build):
        (result,) = precompute.build_year_files_impl(
            "bucket-x", 2026, [national_build.entry]
        )

        assert national_build.ensure_calls == [
            (["populace_cps"], [2026], str(national_build.folder))
        ]
        uploads = national_build.inputs.gcs_client.uploads
        assert [(path, data) for _bucket, path, data, _kwargs in uploads] == [
            (national_build.entry.path, b"h5-bytes")
        ]
        assert result.year == 2026
        assert result.path == national_build.entry.path
        assert result.uploaded is True
        assert result.size_bytes == len(b"h5-bytes")

    def test_refuses_to_build_under_a_mismatched_key(self, national_build):
        mismatched = national_build.entry.model_copy(
            update={"path": "year-files/us/OTHER/file.h5"}
        )

        with pytest.raises(RuntimeError, match="refusing to build"):
            precompute.build_year_files_impl("bucket-x", 2026, [mismatched])
        assert national_build.ensure_calls == []
        assert national_build.inputs.gcs_client.uploads == []

    def test_fails_loudly_when_no_file_is_produced(self, national_build):
        national_build.write_file = False

        with pytest.raises(RuntimeError, match="produced no file"):
            precompute.build_year_files_impl("bucket-x", 2026, [national_build.entry])
        assert national_build.inputs.gcs_client.uploads == []

    def test_an_empty_build_does_nothing(self, national_build):
        assert precompute.build_year_files_impl("bucket-x", 2026, []) == []
        assert national_build.ensure_calls == []


class TestBuildingStateYearFiles:
    """Building, checking and uploading one year's state year files."""

    YEAR = 2026

    @pytest.fixture
    def state_build(self, monkeypatch, tmp_path):
        from fixtures import state_dataset_sources as sources
        from policyengine_simulation_executor import artifact_store
        from policyengine_simulation_executor.prebuilt_cache import state_sources

        inputs = sources.install_state_sources(monkeypatch, RecordingGcsClient())
        state_sources.split_state_sources("bucket-x")
        state = SimpleNamespace(
            uploads=[],
            existing=set(),
            states=inputs.states,
            source_files=inputs.client.objects,
            work_folder=tmp_path / "work",
        )

        def fake_year_file_identity(target):
            digest = f"yf-{target.year}-{target.subset.code}-{target.subset.value}"
            return SimpleNamespace(
                digest=digest,
                store_path=(
                    f"year-files/us/{digest}/{target.dataset}_year_{target.year}.h5"
                ),
                filename=f"{target.dataset}_year_{target.year}.h5",
                folder=target.folder,
            )

        monkeypatch.setattr(
            artifact_keys, "year_file_identity", fake_year_file_identity
        )

        class FakeStore:
            def __init__(self, bucket):
                self.bucket = bucket

            def upload_file(self, path, local_path):
                state.uploads.append((path, Path(local_path)))
                return path not in state.existing

        monkeypatch.setattr(artifact_store, "ArtifactStore", FakeStore)

        state.sources = sources

        def entry(state_code, state_fips):
            target = sources.state_year_file_target(state_code, state_fips, self.YEAR)
            return _entry_for(fake_year_file_identity(target), target)

        state.entry = entry
        return state

    def _build(self, state_build, entries):
        return precompute.build_year_files_impl(
            "bucket-x", self.YEAR, entries, work_folder=state_build.work_folder
        )

    def _both_states(self, state_build):
        return [
            state_build.entry("UT", state_build.sources.UTAH_FIPS),
            state_build.entry("WY", state_build.sources.WYOMING_FIPS),
        ]

    def test_writes_each_state_file_with_only_its_households(self, state_build):
        sources = state_build.sources
        results = self._build(state_build, self._both_states(state_build))

        files = dict(state_build.uploads)
        utah, wyoming = (files[entry.path] for entry in self._both_states(state_build))
        assert sources.stored_ids(utah, "household") == [11, 12, 7]
        assert sources.stored_ids(utah, "person") == [101, 102, 121, 71, 72]
        assert sources.stored_ids(utah, "tax_unit") == [901, 912, 908, 907]
        assert sources.stored_ids(utah, "marital_unit") == [601, 602, 607, 608, 612]
        assert sources.stored_ids(wyoming, "household") == [5, 3]
        assert sources.stored_ids(wyoming, "person") == [51, 31]
        assert sources.stored_ids(wyoming, "spm_unit") == [805, 803]
        assert [(result.path, result.year) for result in results] == [
            (entry.path, 2026) for entry in self._both_states(state_build)
        ]

    def test_every_unit_carries_its_households_weight(self, state_build):
        sources = state_build.sources
        self._build(state_build, self._both_states(state_build))

        utah = state_build.uploads[0][1]
        first, second, third = sources.stored_weights(utah, "household")
        # .py raises every household's weight by the same population growth.
        assert [second / first, third / first] == pytest.approx([3.0, 4.0])
        assert sources.stored_weights(utah, "person") == [
            first,
            first,
            second,
            third,
            third,
        ]
        assert sources.stored_weights(utah, "marital_unit") == [
            first,
            first,
            third,
            third,
            second,
        ]

    def test_state_files_pass_dotpy_reuse_checks(self, state_build):
        from policyengine.tax_benefit_models.us.datasets import (
            _expected_legacy_spm_profile,
            _year_file_request,
        )
        from policyengine.tax_benefit_models.us.legacy_inputs import (
            year_file_stamp_problem,
        )
        from policyengine.tax_benefit_models.us.legacy_spm.record import (
            year_file_problem,
        )

        self._build(state_build, self._both_states(state_build))

        for _path, local in state_build.uploads:
            _stem, expected_identity = _year_file_request(
                state_build.sources.REGIONAL_DATASET,
                str(local.parent),
                allow_local=False,
            )
            assert year_file_stamp_problem(local, identity=expected_identity) is None
            assert (
                year_file_problem(
                    local,
                    _expected_legacy_spm_profile(state_build.sources.REGIONAL_DATASET),
                )
                is None
            )

    def test_dotpy_reuses_a_state_file_without_rebuilding(
        self, state_build, monkeypatch
    ):
        from policyengine.tax_benefit_models.us import datasets as us_datasets

        self._build(state_build, self._both_states(state_build))

        def refuse_to_rebuild(**_kwargs):
            msg = "ensure_datasets rebuilt a baked state file"
            raise AssertionError(msg)

        monkeypatch.setattr(us_datasets, "create_datasets", refuse_to_rebuild)
        utah_folder = state_build.uploads[0][1].parent
        loaded = us_datasets.ensure_datasets(
            datasets=[state_build.sources.REGIONAL_DATASET],
            years=[self.YEAR],
            data_folder=str(utah_folder),
        )

        (dataset,) = loaded.values()
        assert list(dataset.data.household["household_id"]) == [11, 12, 7]

    def test_uploads_each_file_under_its_planned_path(self, state_build):
        entries = self._both_states(state_build)
        state_build.existing.add(entries[1].path)

        results = self._build(state_build, entries)

        assert [path for path, _local in state_build.uploads] == [
            entry.path for entry in entries
        ]
        assert [local.name for _path, local in state_build.uploads] == [
            entry.filename for entry in entries
        ]
        assert [result.uploaded for result in results] == [True, False]
        assert [result.path for result in results] == [entry.path for entry in entries]
        assert all(result.size_bytes > 0 for result in results)
        assert 0 <= results[0].build_seconds <= results[1].build_seconds

    def test_a_missing_state_source_stops_the_build_before_any_upload(
        self, state_build
    ):
        (wyoming_source,) = (
            path for path in state_build.source_files if path.endswith("/WY.h5")
        )
        del state_build.source_files[wyoming_source]

        with pytest.raises(RuntimeError, match="WY"):
            self._build(state_build, self._both_states(state_build))
        assert state_build.uploads == []

    def test_refuses_a_plan_entry_whose_key_differs_in_the_container(self, state_build):
        entry = state_build.entry("UT", state_build.sources.UTAH_FIPS)
        mismatched = entry.model_copy(update={"path": "year-files/us/OTHER/x.h5"})

        with pytest.raises(RuntimeError, match="refusing to build"):
            self._build(state_build, [mismatched])
        assert not state_build.work_folder.exists()

    def test_refuses_a_state_the_container_does_not_target(self, state_build):
        state_build.states.pop()

        with pytest.raises(RuntimeError, match="WY"):
            self._build(state_build, self._both_states(state_build))
        assert not state_build.work_folder.exists()

    def test_refuses_entries_for_another_year(self, state_build):
        entry = state_build.entry("UT", state_build.sources.UTAH_FIPS)

        with pytest.raises(ValueError, match="2027"):
            precompute.build_year_files_impl(
                "bucket-x",
                2027,
                [entry],
                work_folder=state_build.work_folder,
            )
