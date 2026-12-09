"""The UK-wide current-law baseline: precomputed per year, read by UK-wide runs.

The UK national level precomputes one baseline per UK precompute year: the
current-law baseline of an unscoped UK-wide run on the default dataset
(``microcosm_uk_2024_25`` in production, ``enhanced_frs`` in these fixtures).
It goes through the same shared machinery as the US groups' baselines: the
level's ``baseline_targets`` name it, the precompute plans it with
``baseline_target_identity`` (the runtime's own identity rule), computes it on
the national year file and stores it beside that file in the image.

A UK-wide request then loads it as ``hit`` when three things hold, each
checked here: the planned ID is the one the request gets, the baseline sits
in the folder of the year file the request reads, and it carries every
column the request asks for (the defaults plus the UK budget totals).

Groups of nations keep their fixed ID but are not precomputed: nothing sends
them (API v1 sends only ``region``, and the UK has no segmented runs).

The plan tests need the UK precompute years and the national year file that
task 2.2 · 2 adds; until it merges they fail.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fixtures.us_prebuilt_inputs import install_us_prebuilt_inputs
from policyengine_simulation_executor import baseline_artifacts, precompute
from policyengine_simulation_executor import simulation_runtime as runtime
from policyengine_simulation_executor.request_policy import (
    compile_interval_policy,
    normalise_policy,
    parse_year,
)
from policyengine_simulation_executor.simulation_output_budget import (
    configure_budget_total_variables,
)
from policyengine_simulation_executor.stage12_cache import levels
from policyengine_simulation_executor.stage12_cache.levels import (
    DatasetLevel,
    YearFileTarget,
)

UK = "uk"
UK_DATASET = "enhanced_frs"
UK_FOLDER = "prebuilt/uk/enhanced_frs/all"
UK_WIDE_LABEL = "UK-wide"
BUCKET = "bucket-uk"
# The UK-wide 2026 baseline ID ``test_us_artifact_lookup_pins`` pins for the
# runtime; the precompute must plan the same one.
UK_WIDE_2026_ID = "bl3-83544ee09deea7e0"


@pytest.fixture
def inputs(monkeypatch):
    return install_us_prebuilt_inputs(monkeypatch)


def _uk_wide_request(year: int) -> dict:
    """Return the request a UK-wide current-law baseline is precomputed from."""
    return {"country": UK, "scope": "macro", "region": UK, "time_period": year}


def _api_v1_uk_wide_request(year: int) -> dict:
    """Return the payload API v1 sends for a UK-wide report under current law.

    API v1's ``SimulationOptions`` always sets ``region``, sends the year as
    it was asked for (often a string), the current-law baseline as ``{}`` and
    no SPM selection for the UK, and adds the versions it resolved.
    """
    return {
        "spm": None,
        "country": UK,
        "scope": "macro",
        "reform": {"gov.hmrc.income_tax.rates.uk[0].rate": {"2026-01-01": 0.21}},
        "baseline": {},
        "time_period": str(year),
        "include_cliffs": False,
        "region": UK,
        "model_version": "2.0.0",
        "policyengine_version": "4.22.0",
    }


def _national_year_file(year: int) -> YearFileTarget:
    return YearFileTarget(
        country=UK,
        level=DatasetLevel.NATIONAL,
        dataset=UK_DATASET,
        year=year,
        subset=None,
        folder=UK_FOLDER,
    )


def _runtime_baseline_id(params: dict) -> str | None:
    """Return the baseline ID the runtime gives the request's baseline.

    Resolves the region and dataset as ``run_simulation_impl`` does, turns
    the request's ``baseline`` into a policy as it and ``_build_simulation``
    do, then asks ``deterministic_baseline_id`` as ``_build_simulation`` does.
    """
    country_module = runtime._country_module(UK)
    region = runtime.resolve_region(
        country_module=country_module, country=UK, params=params
    )
    dataset = runtime._resolve_dataset_selection(params, region_resolution=region)
    year = parse_year(params)
    policy = compile_interval_policy(
        normalise_policy(params.get("baseline")),
        country_module=country_module,
        year=year,
    )
    return baseline_artifacts.deterministic_baseline_id(
        baseline_artifacts.BaselineIdentityRequest(
            params,
            country=UK,
            dataset=dataset,
            policy=policy,
            region_code=region.code,
            scoping_strategy=region.scoping_strategy,
            year=year,
            state_code=region.state_code,
        )
    )


class TestUkBaselineSettings:
    def test_the_uk_precomputes_national_and_local_area_baselines(self):
        prebuilt = levels.prebuilt_for(UK)

        assert prebuilt.baseline_levels == (
            DatasetLevel.NATIONAL,
            DatasetLevel.LOCAL_AREA,
        )

    @pytest.mark.usefixtures("inputs")
    @pytest.mark.parametrize("year", [2026, 2027, 2025])
    def test_the_national_level_owns_one_uk_wide_baseline_per_year(self, year):
        handler = levels.handler_for(UK, DatasetLevel.NATIONAL)

        targets = handler.baseline_targets(year)

        assert len(targets) == 1
        [target] = targets
        assert (target.country, target.level, target.year, target.label) == (
            UK,
            DatasetLevel.NATIONAL,
            year,
            UK_WIDE_LABEL,
        )
        assert target.request == _uk_wide_request(year)
        assert target.year_file == _national_year_file(year)

    @pytest.mark.usefixtures("inputs")
    def test_nations_precompute_no_baseline(self):
        # The local-area level's UK-wide breakdown baseline is pinned in
        # test_prebuilt_levels.
        assert levels.handler_for(UK, DatasetLevel.NATION).baseline_targets(2026) == []


@pytest.mark.usefixtures("inputs")
class TestThePlannedBaselineIsTheOneAUkWideRequestReads:
    @pytest.mark.parametrize("year", [2026, 2027, 2025])
    def test_the_planned_id_is_the_one_an_api_v1_request_gets(self, year):
        targets = levels.handler_for(UK, DatasetLevel.NATIONAL).baseline_targets(year)
        assert len(targets) == 1

        planned = precompute.baseline_target_identity(targets[0])

        assert planned is not None
        assert planned.region == "national"
        assert planned.scope_key is None
        assert planned.year_file.folder == UK_FOLDER
        assert planned.simulation_id == _runtime_baseline_id(
            _api_v1_uk_wide_request(year)
        )

    def test_the_2026_baseline_has_the_runtimes_pinned_id(self):
        targets = levels.handler_for(UK, DatasetLevel.NATIONAL).baseline_targets(2026)
        assert len(targets) == 1

        planned = precompute.baseline_target_identity(targets[0])

        assert planned.simulation_id == UK_WIDE_2026_ID
        assert planned.store_path == (
            "baselines/uk/83544ee09deea7e005e67260e709d95791ae00eff91e1ac4297205b675f1a98b/bl3-83544ee09deea7e0.h5"
        )

    def test_a_request_without_a_region_gets_the_same_id(self):
        params = _api_v1_uk_wide_request(2026)
        del params["region"]

        assert _runtime_baseline_id(params) == UK_WIDE_2026_ID


def test_a_precomputed_baseline_carries_the_columns_a_uk_wide_request_asks_for():
    """The precompute adds the same output variables a UK request adds.

    ``run_simulation_impl`` adds the UK budget totals to the baseline before
    it runs; the precompute adds the UK settings' baseline outputs. If they
    differed, every UK-wide request would find the stored baseline
    ``incomplete`` and compute it again.
    """
    precomputed = SimpleNamespace(extra_variables={})
    requested = SimpleNamespace(extra_variables={})

    levels.prebuilt_for(UK).prepare_baseline_outputs(precomputed)
    configure_budget_total_variables(UK, requested)

    assert precomputed.extra_variables == requested.extra_variables
    assert precomputed.extra_variables["household"][0] == "gov_tax"


@pytest.mark.usefixtures("inputs")
class TestTheUkPlan:
    """These need the UK years and national year file of task 2.2 · 2."""

    def test_the_plan_has_one_uk_wide_baseline_per_year_on_its_year_file(self):
        plan = precompute.plan_artifacts_impl(BUCKET, UK)

        year_file_paths = {entry.year: entry.path for entry in plan.year_files}
        assert [(entry.year, entry.level, entry.label) for entry in plan.baselines] == [
            (2026, DatasetLevel.NATIONAL, UK_WIDE_LABEL),
            (2027, DatasetLevel.NATIONAL, UK_WIDE_LABEL),
            (2025, DatasetLevel.NATIONAL, UK_WIDE_LABEL),
        ]
        for entry in plan.baselines:
            assert entry.region == "national"
            assert entry.request == _uk_wide_request(entry.year)
            assert entry.folder == UK_FOLDER
            assert entry.year_file_path == year_file_paths[entry.year]
            assert entry.simulation_id == _runtime_baseline_id(
                _api_v1_uk_wide_request(entry.year)
            )
            assert entry.path.startswith("baselines/uk/")
            assert entry.exists is False

    def test_a_stored_baseline_is_not_computed_again(self, inputs):
        first = precompute.plan_artifacts_impl(BUCKET, UK)
        assert first.baselines
        inputs.gcs_client.objects[first.baselines[0].path] = b"stored"

        plan = precompute.plan_artifacts_impl(BUCKET, UK)
        work = precompute.select_work(plan, force=False)

        assert plan.baselines[0].exists is True
        assert [entry.year for entry in work.baselines] == [2027, 2025]
