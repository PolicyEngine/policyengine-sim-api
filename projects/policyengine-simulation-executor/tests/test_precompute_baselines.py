"""Tests for computing the precompute's baselines and checking their determinism."""

import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import ClassVar

import pandas as pd
import pytest
from fixtures.wrapper_spm import wrapper_storage_id
from policyengine_simulation_executor import precompute, precompute_baselines
from policyengine_simulation_executor.artifact_keys import canonical_digest
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    PrebuiltFolder,
)
from policyengine_simulation_executor.precompute_models import BaselinePlanEntry


def _recording_lookup(state):
    """Return a prebuilt-folder lookup that records calls and finds ``state.folder``."""

    def prebuilt_dataset_folder(run, data_folder):
        state.lookups.append((run, data_folder))
        if state.prebuilt_folder is None:
            return None
        return PrebuiltFolder(folder=state.prebuilt_folder, dataset_source=None)

    return prebuilt_dataset_folder


def _baseline_entry(simulation_id, storage_id=None):
    return BaselinePlanEntry(
        country="us",
        level=DatasetLevel.STATE_GROUP,
        year=2026,
        region="region_group/state/ca+state/wv",
        label="group 1 of 20",
        request={
            "country": "us",
            "scope": "macro",
            "region_group": ["state/ca", "state/wv"],
            "time_period": 2026,
        },
        year_file_path="year-files/us/yf-2026/populace_year_2026.h5",
        year_file_filename="populace_year_2026.h5",
        folder="prebuilt/us/populace_cps/all",
        digest="bl-d",
        path=f"baselines/us/bl-d/{storage_id or simulation_id}.h5",
        simulation_id=simulation_id,
        storage_id=storage_id or simulation_id,
        exists=False,
    )


class TestComputeBaselineImpl:
    @pytest.fixture
    def cohort_stubs(self, monkeypatch, tmp_path):
        from policyengine_simulation_executor import artifact_store
        from policyengine_simulation_executor import simulation_runtime as sr
        from policyengine_simulation_executor.baseline_artifacts import (
            ArtifactBaselineSimulation,
        )

        folder = tmp_path / "prebuilt" / "us" / "populace_cps" / "all"
        state = SimpleNamespace(
            folder=folder,
            data_folder=tmp_path,
            downloads=[],
            uploads=[],
            configured=[],
            lookups=[],
            prebuilt_folder=str(folder),
        )

        class StubBaseline(ArtifactBaselineSimulation):
            def ensure(self):
                self._artifact_outcome = "miss"
                (folder / f"{self.id}.h5").write_bytes(b"artifact-bytes")

        class SilentBaseline(ArtifactBaselineSimulation):
            def ensure(self):
                self._artifact_outcome = "miss"

        class SPMStubBaseline(ArtifactBaselineSimulation):
            """A baseline that names its artifact the way the wrapper does.

            The canonical wrapper derives ``storage_id`` from the resolved
            selection and saves under it; ``compute_baseline_impl`` plans a
            path from the identity's own derivation and refuses to act when
            the two disagree. Only a stub that computes its side
            independently can show the guard passing rather than aborting.
            """

            @property
            def spm_config(self):
                return state.spm

            @property
            def storage_id(self):
                return wrapper_storage_id(self.id, self.spm_config)

            def ensure(self):
                self._artifact_outcome = "miss"
                (folder / f"{self.storage_id}.h5").write_bytes(b"artifact-bytes")

        state.spm = None
        state.baseline = StubBaseline.model_construct(id="bl3-cohort")
        state.make_silent = lambda: SilentBaseline.model_construct(id="bl3-cohort")
        state.make_spm = lambda sim_id="bl3-cohort": SPMStubBaseline.model_construct(
            id=sim_id
        )

        class FakeStore:
            def __init__(self, bucket):
                self.bucket = bucket

            def download_file(self, path, local_path):
                state.downloads.append((path, str(local_path)))
                Path(local_path).parent.mkdir(parents=True, exist_ok=True)
                Path(local_path).write_bytes(b"dataset-bytes")

            def upload_file(self, path, local_path):
                state.uploads.append((path, str(local_path)))
                return True

        fake_analysis = ModuleType("policyengine.tax_benefit_models.us.analysis")
        fake_analysis.configure_budgetary_impact_variables = lambda baseline, reform: (
            state.configured.append((baseline, reform))
        )
        monkeypatch.setitem(
            sys.modules, "policyengine.tax_benefit_models.us.analysis", fake_analysis
        )

        monkeypatch.setattr(
            precompute_baselines, "prebuilt_dataset_folder", _recording_lookup(state)
        )
        monkeypatch.setattr(artifact_store, "ArtifactStore", FakeStore)
        monkeypatch.setattr(sr, "resolve_data_folder", lambda: str(tmp_path))
        monkeypatch.setattr(sr, "_country_module", lambda _country: SimpleNamespace())
        monkeypatch.setattr(
            sr,
            "resolve_region",
            lambda **_kwargs: SimpleNamespace(
                code="state/ca+state/wv",
                scoping_strategy="scoping",
                dataset_reference=None,
            ),
        )

        def load_dataset(_params, *, country_module, selection, data_folder):
            state.load_folder = data_folder
            state.load_selection = selection
            return "dataset"

        monkeypatch.setattr(sr, "_load_dataset", load_dataset)
        monkeypatch.setattr(
            sr, "_build_simulation", lambda _params, **_kwargs: state.baseline
        )
        return state

    def _entry(self, sim_id="bl3-cohort", storage_id=None):
        return _baseline_entry(sim_id, storage_id)

    def test_downloads_dataset_configures_extras_and_uploads(self, cohort_stubs):
        result = precompute.compute_baseline_impl("bucket-x", self._entry())
        assert cohort_stubs.downloads == [
            (
                "year-files/us/yf-2026/populace_year_2026.h5",
                str(cohort_stubs.folder / "populace_year_2026.h5"),
            )
        ]
        # The year file is read from the prebuilt folder its run reads.
        assert cohort_stubs.load_folder == str(cohort_stubs.folder)
        assert [data_folder for _run, data_folder in cohort_stubs.lookups] == [
            str(cohort_stubs.data_folder)
        ]
        # The extras configuration is load-bearing: without it every
        # production request fails the column guard and recomputes.
        assert cohort_stubs.configured == [
            (cohort_stubs.baseline, cohort_stubs.baseline)
        ]
        assert cohort_stubs.uploads == [
            (
                "baselines/us/bl-d/bl3-cohort.h5",
                str(cohort_stubs.folder / "bl3-cohort.h5"),
            )
        ]
        assert result.simulation_id == "bl3-cohort"
        assert result.outcome == "miss"
        assert result.uploaded is True
        assert result.size_bytes == len(b"artifact-bytes")

    def test_present_local_dataset_skips_download(self, cohort_stubs):
        cohort_stubs.folder.mkdir(parents=True)
        (cohort_stubs.folder / "populace_year_2026.h5").write_bytes(b"already-here")
        precompute.compute_baseline_impl("bucket-x", self._entry())
        assert cohort_stubs.downloads == []

    def test_refuses_to_act_under_a_mismatched_id(self, cohort_stubs):
        with pytest.raises(RuntimeError, match="refusing to act"):
            precompute.compute_baseline_impl("bucket-x", self._entry("bl3-other"))
        assert cohort_stubs.uploads == []

    def test_refuses_a_year_file_its_run_would_not_read(self, cohort_stubs):
        cohort_stubs.prebuilt_folder = None
        with pytest.raises(RuntimeError, match="not one its run would read"):
            precompute.compute_baseline_impl("bucket-x", self._entry())
        assert cohort_stubs.uploads == []

    def test_refuses_a_mismatched_planned_storage_id(self, cohort_stubs):
        entry = self._entry(storage_id="bl3-cohort-spm-planned")
        with pytest.raises(RuntimeError, match="storage ids disagree"):
            precompute.compute_baseline_impl("bucket-x", entry)
        assert cohort_stubs.configured == []
        assert cohort_stubs.uploads == []
        assert not (cohort_stubs.folder / "bl3-cohort.h5").exists()

    @staticmethod
    def _planned_identity(selection):
        """Return a real ``BaselineIdentity``, not a restated expression.

        The plan the deploy publishes comes from this object's properties,
        so keying the test off them is what makes the write path a
        writer==reader check: reformat or truncate ``storage_id``'s digest
        and the container -- which derives its own the wrapper's way -- no
        longer names the planned file.
        """
        from policyengine_simulation_executor.artifact_keys import (
            BaselineIdentity,
            YearFileIdentity,
        )

        return BaselineIdentity(
            spm=selection,
            region="region_group/state/ca+state/wv",
            scope_key="scoping",
            year_file=YearFileIdentity(
                country="us",
                dataset="populace_cps",
                dataset_sha256=None,
                data_version="1.2.3",
                data_artifact_revision="rev-abc",
                certification_fingerprint=None,
                year=2026,
                subset=None,
                packages={"policyengine": "4.22.0"},
                spm=selection,
                stem="populace",
                folder="prebuilt/us/populace_cps/all",
            ),
        )

    def test_publishes_a_selection_scoped_artifact_under_the_planned_path(
        self, cohort_stubs
    ):
        """The canonical write path, end to end through the guard.

        Nothing else in hermetic CI runs ``compute_baseline_impl`` with a
        selection: the identity's storage id was only ever compared to
        itself, and the one case that reached the guard covered the abort.
        Here the plan is the planner's own ``BaselineIdentity`` and
        the container names its artifact the wrapper's way, so the guard
        passing at all is the claim -- if the two derivations differed, no
        canonical artifact could be published and the deploy would be
        blocked.
        """
        selection = {
            "forecast_content_sha256": "a" * 64,
            "scenario": "ce_trend",
            "geography_kind": "national",
            "geography_id": None,
            "county_vintage": "2020",
            "as_of": None,
        }
        planned = self._planned_identity(selection)
        cohort_stubs.spm = selection
        cohort_stubs.baseline = cohort_stubs.make_spm(planned.simulation_id)

        entry = self._entry(planned.simulation_id, planned.storage_id)
        entry.digest = planned.digest
        entry.path = planned.store_path

        result = precompute.compute_baseline_impl("bucket-x", entry)

        assert cohort_stubs.uploads == [
            (
                planned.store_path,
                str(cohort_stubs.folder / f"{planned.storage_id}.h5"),
            )
        ]
        assert result.simulation_id == planned.simulation_id
        assert result.uploaded is True
        assert result.size_bytes == len(b"artifact-bytes")
        # The digest the container computed is the one the planner planned.
        assert planned.storage_id == wrapper_storage_id(
            planned.simulation_id, selection
        )
        # A selection-free plan for the same cohort is a different artifact.
        assert planned.storage_id != planned.simulation_id

    def test_refuses_a_selection_scoped_plan_the_container_does_not_share(
        self, cohort_stubs
    ):
        """Abort when the container resolved a different SPM selection than the plan.

        This is the abort the review worried about, under a real selection: a
        container that resolved a different selection names a different
        artifact, and nothing is published.
        """
        cohort_stubs.spm = {"scenario": "zero_real"}
        cohort_stubs.baseline = cohort_stubs.make_spm()
        entry = self._entry(
            storage_id=f"bl3-cohort-spm-{canonical_digest({'scenario': 'ce_trend'})}"
        )
        with pytest.raises(RuntimeError, match="storage ids disagree"):
            precompute.compute_baseline_impl("bucket-x", entry)
        assert cohort_stubs.configured == []
        assert cohort_stubs.uploads == []

    def test_a_uk_wide_breakdown_baseline_is_computed_on_the_routed_dataset(
        self, cohort_stubs, monkeypatch
    ):
        from policyengine_simulation_executor import simulation_runtime as sr
        from policyengine_simulation_executor import uk_local_authority_metadata
        from policyengine_simulation_executor.prebuilt_cache import levels_uk

        national = sr.DatasetSelection("enhanced_frs", "hf://uk", is_default=True)
        dense = sr.DatasetSelection("microcosm_dense", "hf://dense", is_default=False)
        monkeypatch.setattr(
            uk_local_authority_metadata,
            "routed_uk_area_dataset_name",
            lambda: dense.name,
        )
        monkeypatch.setattr(
            sr,
            "resolve_region",
            lambda **_kwargs: sr.RegionResolution(
                code="uk", dataset_reference=national.name
            ),
        )
        monkeypatch.setattr(
            sr,
            "_resolve_dataset_selection",
            lambda _params, *, region_resolution: (
                dense if region_resolution.dataset_reference == dense.name else national
            ),
        )
        built_on = []
        monkeypatch.setattr(
            sr,
            "_build_simulation",
            lambda _params, *, dataset_selection, **_kwargs: (
                built_on.append(dataset_selection) or cohort_stubs.baseline
            ),
        )
        monkeypatch.setattr(
            levels_uk,
            "configure_budget_total_variables",
            lambda country, *simulations: cohort_stubs.configured.append(
                (country, *simulations)
            ),
        )
        folder = "prebuilt/uk/microcosm_dense/all"
        cohort_stubs.prebuilt_folder = str(cohort_stubs.data_folder / folder)
        entry = BaselinePlanEntry(
            country="uk",
            level=DatasetLevel.LOCAL_AREA,
            year=2026,
            region="national",
            label="UK-wide local-area breakdown",
            request={
                "country": "uk",
                "scope": "macro",
                "region": "uk",
                "time_period": 2026,
                "breakdown": "local_areas",
            },
            year_file_path="year-files/uk/yf-dense/microcosm_dense_year_2026.h5",
            year_file_filename="microcosm_dense_year_2026.h5",
            folder=folder,
            digest="bl-dense",
            path="baselines/uk/bl-dense/bl3-cohort.h5",
            simulation_id="bl3-cohort",
            storage_id="bl3-cohort",
            exists=False,
        )

        precompute_baselines._prepare_baseline("bucket-x", entry)

        # The routed dataset is looked up, loaded and simulated, as a
        # breakdown's run does; never the national dataset its region names.
        assert [run.dataset for run, _data_folder in cohort_stubs.lookups] == [dense]
        assert cohort_stubs.load_selection == dense
        assert built_on == [dense]
        assert cohort_stubs.load_folder == cohort_stubs.prebuilt_folder
        assert cohort_stubs.configured == [("uk", cohort_stubs.baseline)]

    def test_refuses_a_plain_simulation(self, cohort_stubs):
        cohort_stubs.baseline = SimpleNamespace(id="bl3-cohort")
        with pytest.raises(RuntimeError, match="plain Simulation"):
            precompute.compute_baseline_impl("bucket-x", self._entry())
        assert cohort_stubs.uploads == []

    def test_fails_loudly_when_ensure_leaves_no_artifact(self, cohort_stubs):
        cohort_stubs.baseline = cohort_stubs.make_silent()
        with pytest.raises(RuntimeError, match="left no artifact"):
            precompute.compute_baseline_impl("bucket-x", self._entry())
        assert cohort_stubs.uploads == []


class TestVerifyDeterminismImpl:
    """The determinism gate's comparator must never fail open.

    It is the pipeline's only correctness check.
    """

    @pytest.fixture
    def run_verification(self, monkeypatch, tmp_path):
        """Run the determinism gate on stubbed loaded and recomputed frames."""

        def verify(loaded, recomputed, *, outcome="hit", on_disk=True):
            downloads = []
            captured = []

            class FakeStore:
                def download_file(self, path, local_path):
                    downloads.append(path)
                    Path(local_path).write_bytes(b"artifact")

            class FakeBaseline:
                id = "bl3-verify"
                dataset = "dataset"
                tax_benefit_model_version = "model-version"
                scoping_strategy = "scoping"
                extra_variables: ClassVar[dict[str, int]] = {"extra": 1}
                artifact_outcome = None

                def ensure(self):
                    self.artifact_outcome = outcome
                    self.output_dataset = SimpleNamespace(
                        data=SimpleNamespace(entity_data=loaded)
                    )

            class FakeFresh:
                def __init__(self, **kwargs):
                    captured.append(kwargs)

                def run(self):
                    self.output_dataset = SimpleNamespace(
                        data=SimpleNamespace(entity_data=recomputed)
                    )

            monkeypatch.setattr(
                precompute_baselines,
                "_prepare_baseline",
                lambda _bucket, _expected: (FakeStore(), tmp_path, FakeBaseline()),
            )
            monkeypatch.setattr("policyengine.core.Simulation", FakeFresh)
            if on_disk:
                (tmp_path / "bl3-verify.h5").write_bytes(b"artifact")
            entry = _baseline_entry("bl3-verify").model_copy(
                update={"digest": "d", "path": "baselines/us/d/bl3-verify.h5"}
            )
            verdict = precompute.verify_determinism_impl("bucket-x", entry)
            return verdict, downloads, captured

        return verify

    def _frames(self, age=(30.0, 40.0)):
        return {"person": pd.DataFrame({"age": list(age)})}

    def test_identical_frames_pass(self, run_verification):
        verdict, downloads, _ = run_verification(self._frames(), self._frames())
        assert verdict.equal is True
        assert verdict.differences == []
        assert downloads == []

    def test_value_difference_fails(self, run_verification):
        verdict, _, _ = run_verification(self._frames(), self._frames(age=(30.0, 41.0)))
        assert verdict.equal is False
        assert verdict.differences == ["person.age: values differ"]

    def test_dtype_difference_fails(self, run_verification):
        left = {"person": pd.DataFrame({"age": pd.array([30, 40], dtype="int64")})}
        right = {"person": pd.DataFrame({"age": pd.array([30.0, 40.0])})}
        verdict, _, _ = run_verification(left, right)
        assert verdict.equal is False
        assert verdict.differences == ["person.age: dtype differs"]

    def test_column_asymmetry_fails(self, run_verification):
        right = {"person": pd.DataFrame({"age": [30.0, 40.0], "income": [1.0, 2.0]})}
        verdict, _, _ = run_verification(self._frames(), right)
        assert verdict.equal is False
        assert verdict.differences == ["person.income: only on one side"]

    def test_missing_entity_fails(self, run_verification):
        verdict, _, _ = run_verification(self._frames(), {})
        assert verdict.equal is False
        assert verdict.differences == ["person: missing on one side"]

    def test_differences_are_truncated_but_verdict_stays_false(self, run_verification):
        left = {"person": pd.DataFrame({f"c{i}": [1.0] for i in range(60)})}
        right = {"person": pd.DataFrame({f"c{i}": [2.0] for i in range(60)})}
        verdict, _, _ = run_verification(left, right)
        assert verdict.equal is False
        assert len(verdict.differences) == 50

    def test_unloadable_artifact_fails_loudly(self, run_verification):
        with pytest.raises(RuntimeError, match="could not load the artifact"):
            run_verification(
                self._frames(),
                self._frames(),
                outcome="incomplete",
            )

    def test_absent_artifact_is_downloaded_first(self, run_verification):
        verdict, downloads, _ = run_verification(
            self._frames(), self._frames(), on_disk=False
        )
        assert downloads == ["baselines/us/d/bl3-verify.h5"]
        assert verdict.equal is True

    def test_fresh_run_reuses_the_baseline_inputs(self, run_verification):
        _, _, captured = run_verification(self._frames(), self._frames())
        assert captured == [
            {
                "dataset": "dataset",
                "tax_benefit_model_version": "model-version",
                "policy": None,
                "scoping_strategy": "scoping",
                "extra_variables": {"extra": 1},
            }
        ]
