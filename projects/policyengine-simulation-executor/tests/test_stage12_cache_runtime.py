"""Unit tests for independent Stage 12 cache identities and loading."""

from __future__ import annotations

from types import SimpleNamespace

import pandas as pd
import pytest
from policyengine.core import Simulation
from policyengine_simulation_contract.stage12_bundle import (
    ResolvedStage12Bundle,
    Stage12BundleManifest,
    Stage12CountryBundle,
    Stage12Dataset,
)
from policyengine_simulation_contract.stage12_execution import SimulationRole
from policyengine_simulation_executor.stage12_cache.keys import (
    canonical_digest,
    collect_baseline_identity,
    collect_dataset_identity,
)
from policyengine_simulation_executor.stage12_runtime.cached_simulation import (
    CACHE_HIT,
    CACHE_INCOMPLETE,
    CACHE_MISS,
    Stage12CachedSimulation,
    qualifying_cache_identity,
)
from stage12_runtime_support import planned_simulation

# A resolved selection, as normalize_runtime_spm returns for every US request.
SPM_SELECTION = {
    "forecast_content_sha256": "e" * 64,
    "scenario": "ce_trend",
    "geography_kind": "county",
    "geography_id": None,
    "county_vintage": "2020",
    "as_of": None,
}


def _resolved() -> ResolvedStage12Bundle:
    dataset = Stage12Dataset(
        identity="populace_us_2024",
        uri="hf://policyengine/data/populace_us_2024.h5@revision",
        artifact_revision="revision",
        sha256="a" * 64,
        repo_type="dataset",
    )
    country = Stage12CountryBundle(
        country="us",
        country_package_name="policyengine-us",
        country_package_version="1.0.0",
        country_package_requirement="policyengine-us==1.0.0",
        data_package_name="policyengine-us-data",
        data_package_version="2.0.0",
        data_release_version="2.0.0",
        data_artifact_revision="revision",
        default_dataset=dataset.identity,
        default_dataset_uri=dataset.uri,
        datasets=(dataset,),
    )
    return ResolvedStage12Bundle(
        bundle=Stage12BundleManifest(
            policyengine_version="5.2.0",
            policyengine_requirement="policyengine==5.2.0",
            core_package_version="3.0.0",
            core_package_requirement="policyengine-core==3.0.0",
            countries=(country,),
        ),
        bundle_manifest_sha256="b" * 64,
    )


def _run(strategy, *, is_default: bool = True):
    """Return the resolved run a region-group request gives, with ``strategy``."""
    from policyengine_simulation_executor.simulation_runtime import (
        DatasetSelection,
        RegionResolution,
    )
    from policyengine_simulation_executor.stage12_cache.levels import RunScope

    return RunScope(
        country="us",
        year=2026,
        region=RegionResolution(
            code="region_group/state/ca", scoping_strategy=strategy
        ),
        dataset=DatasetSelection(
            name="populace_us_2024",
            uri="hf://policyengine/data/populace_us_2024.h5@revision",
            is_default=is_default,
        ),
    )


def _strategy():
    from policyengine.core.scoping_strategy import (
        RegionGroupStrategy,
        RowFilterStrategy,
    )

    return RegionGroupStrategy(
        members=[RowFilterStrategy(variable_name="state_code", variable_value="CA")]
    )


def test_cache_writer_and_reader_share_full_identity() -> None:
    simulation = planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"options": {"region_group": ["state/ca"]}}
    )
    resolved = _resolved()
    strategy = _strategy()

    reader = qualifying_cache_identity(
        simulation,
        resolved=resolved,
        run=_run(strategy),
        spm=SPM_SELECTION,
    )
    writer = collect_baseline_identity(
        simulation,
        resolved=resolved,
        region_codes=("state/ca",),
        scope_key=strategy.cache_key,
        spm=SPM_SELECTION,
    )

    assert reader == writer
    assert reader is not None
    assert reader.simulation_id.startswith("stage12-bl1-")
    # Named as .py's Simulation.storage_id names the file it saves and loads.
    assert reader.filename == (
        f"{reader.simulation_id}-spm-{canonical_digest(SPM_SELECTION)}.h5"
    )
    assert reader.store_path.endswith(f"/{reader.filename}")


def test_dataset_and_baseline_inputs_rotate_cache_identity() -> None:
    resolved = _resolved()
    first = collect_dataset_identity(resolved, country="us", year=2026)
    later = collect_dataset_identity(resolved, country="us", year=2027)
    assert first.digest != later.digest

    simulation = planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"options": {"region_group": ["state/ca"]}}
    )
    ca = collect_baseline_identity(
        simulation,
        resolved=resolved,
        region_codes=("state/ca",),
        scope_key="state/ca",
        spm=SPM_SELECTION,
    )
    ny = collect_baseline_identity(
        simulation,
        resolved=resolved,
        region_codes=("state/ny",),
        scope_key="state/ny",
        spm=SPM_SELECTION,
    )
    national_spm = collect_baseline_identity(
        simulation,
        resolved=resolved,
        region_codes=("state/ca",),
        scope_key="state/ca",
        spm={**SPM_SELECTION, "geography_kind": "national"},
    )
    first_entity = simulation.output_plan.entities[0]
    changed_plan = collect_baseline_identity(
        simulation.model_copy(
            update={
                "output_plan": simulation.output_plan.model_copy(
                    update={
                        "entities": (
                            first_entity.model_copy(
                                update={
                                    "materialized_variables": (
                                        *first_entity.materialized_variables,
                                        "new_cache_variable",
                                    )
                                }
                            ),
                            *simulation.output_plan.entities[1:],
                        )
                    }
                )
            }
        ),
        resolved=resolved,
        region_codes=("state/ca",),
        scope_key="state/ca",
        spm=SPM_SELECTION,
    )
    assert ca.digest != ny.digest
    assert changed_plan.digest != ca.digest
    assert national_spm.digest != ca.digest


def test_only_current_law_default_dataset_baseline_qualifies() -> None:
    baseline = planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"options": {"region_group": ["state/ca"]}}
    )
    kwargs = {
        "resolved": _resolved(),
        "run": _run(_strategy()),
        "spm": SPM_SELECTION,
    }
    assert qualifying_cache_identity(baseline, **kwargs) is not None
    assert (
        qualifying_cache_identity(
            baseline.model_copy(update={"role": SimulationRole.REFORM}), **kwargs
        )
        is None
    )
    assert (
        qualifying_cache_identity(
            baseline.model_copy(update={"policy": {"reform": {"2026": 1}}}),
            **kwargs,
        )
        is None
    )
    assert (
        qualifying_cache_identity(
            baseline, **{**kwargs, "run": _run(_strategy(), is_default=False)}
        )
        is None
    )


def _scoping_strategy(name):
    from policyengine.core.scoping_strategy import (
        RegionGroupStrategy,
        RowFilterStrategy,
    )

    class KeylessRegionGroup(RegionGroupStrategy):
        """A region group whose scope reports no cache key."""

        @property
        def cache_key(self) -> str:
            return ""

    california = RowFilterStrategy(variable_name="state_code", variable_value="CA")
    return {
        "none": None,
        "row-filter": california,
        "region-group": _strategy(),
        "keyless-region-group": KeylessRegionGroup(members=[california]),
    }[name]


@pytest.mark.parametrize(
    ("options", "strategy_name"),
    [
        pytest.param({"region_group": ["state/ca"]}, "none", id="no-scoping-strategy"),
        pytest.param(
            {"region_group": ["state/ca"]}, "row-filter", id="not-a-region-group"
        ),
        pytest.param({}, "region-group", id="no-region-group"),
        pytest.param({"region_group": []}, "region-group", id="empty-region-group"),
        pytest.param(
            {"region_group": "state/ca"}, "region-group", id="region-group-not-a-list"
        ),
        pytest.param(
            {"region_group": ["country/us"]}, "region-group", id="non-state-region"
        ),
        pytest.param(
            {"region_group": ["state/ca", 3]}, "region-group", id="non-text-region"
        ),
        pytest.param(
            {"region_group": ["state/ca"]},
            "keyless-region-group",
            id="scope-without-cache-key",
        ),
    ],
)
def test_only_a_state_region_group_with_a_scope_cache_key_qualifies(
    options, strategy_name
) -> None:
    baseline = planned_simulation(SimulationRole.BASELINE).model_copy(
        update={"options": options}
    )

    assert (
        qualifying_cache_identity(
            baseline,
            resolved=_resolved(),
            run=_run(_scoping_strategy(strategy_name)),
            spm=SPM_SELECTION,
        )
        is None
    )


def _cached_model() -> Stage12CachedSimulation:
    model = Stage12CachedSimulation.model_construct(
        id="stage12-bl1-test",
        output_dataset=None,
        dataset=SimpleNamespace(year=2026),
        tax_benefit_model_version=None,
        policy=None,
        scoping_strategy=None,
        extra_variables={},
        dynamic=None,
    )
    model.configure_stage12_cache(
        planned_simulation(SimulationRole.BASELINE).output_plan
    )
    return model


def _output(*, complete: bool = True):
    household = {
        "household_id": pd.Series([1], dtype="int64"),
        "household_net_income": pd.Series([1.0], dtype="float32"),
    }
    if not complete:
        household.pop("household_net_income")
    return SimpleNamespace(
        data=SimpleNamespace(
            entity_data={
                "household": pd.DataFrame(household),
                "person": pd.DataFrame(
                    {
                        "age": [30],
                        "household_id": [1],
                        "person_id": [1],
                    }
                ),
            }
        )
    )


def test_cached_simulation_reports_hit_and_miss(monkeypatch) -> None:
    hit = _cached_model()
    monkeypatch.setattr(
        Simulation,
        "ensure",
        lambda self: setattr(self, "output_dataset", _output()),
    )
    hit.ensure()
    assert hit.stage12_cache_outcome == CACHE_HIT

    miss = _cached_model()

    def ensure_by_running(self):
        self.run()

    monkeypatch.setattr(Simulation, "ensure", ensure_by_running)
    monkeypatch.setattr(
        Simulation,
        "run",
        lambda self: setattr(self, "output_dataset", _output()),
    )
    miss.ensure()
    assert miss.stage12_cache_outcome == CACHE_MISS


def test_incomplete_cache_recalculates(monkeypatch) -> None:
    model = _cached_model()
    monkeypatch.setattr(
        Simulation,
        "ensure",
        lambda self: setattr(self, "output_dataset", _output(complete=False)),
    )
    monkeypatch.setattr(
        Simulation,
        "run",
        lambda self: setattr(self, "output_dataset", _output()),
    )
    monkeypatch.setattr(Simulation, "save", lambda self: None)

    model.ensure()

    assert model.stage12_cache_outcome == CACHE_INCOMPLETE
    assert "household_net_income" in model.output_dataset.data.entity_data["household"]


def test_incomplete_cache_leaves_no_incomplete_output_in_memory(monkeypatch) -> None:
    """.py cached the incomplete output when it loaded the file; it is cleared."""
    from policyengine.core.simulation import _cache

    def load_incomplete_file_and_cache_it(simulation: Simulation) -> None:
        simulation.output_dataset = _output(complete=False)
        _cache.add(simulation.storage_id, simulation.model_copy())

    model = _cached_model()
    monkeypatch.setattr(Simulation, "ensure", load_incomplete_file_and_cache_it)
    monkeypatch.setattr(
        Simulation,
        "run",
        lambda self: setattr(self, "output_dataset", _output()),
    )
    monkeypatch.setattr(Simulation, "save", lambda self: None)
    try:
        model.ensure()

        assert model.stage12_cache_outcome == CACHE_INCOMPLETE
        assert _cache.get(model.storage_id) is None
    finally:
        _cache.clear()


def _ensure_by_running(simulation: Simulation) -> None:
    """Stand in for .py's ``ensure()`` refusing what is stored and running."""
    simulation.run()


def _cached_model_reading_from(folder) -> Stage12CachedSimulation:
    model = _cached_model()
    model.dataset = SimpleNamespace(
        year=2026, filepath=str(folder / "populace_us_2024_year_2026.h5")
    )
    return model


def test_a_saved_file_dotpy_refuses_is_incomplete(monkeypatch, tmp_path) -> None:
    model = _cached_model_reading_from(tmp_path)
    (tmp_path / f"{model.storage_id}.h5").write_bytes(b"saved for another request")
    monkeypatch.setattr(Simulation, "ensure", _ensure_by_running)
    monkeypatch.setattr(
        Simulation, "run", lambda self: setattr(self, "output_dataset", _output())
    )

    model.ensure()

    assert model.stage12_cache_outcome == CACHE_INCOMPLETE


def test_a_cached_output_dotpy_refuses_is_incomplete(monkeypatch, tmp_path) -> None:
    from policyengine.core.simulation import _cache

    model = _cached_model_reading_from(tmp_path)
    _cache.add(model.storage_id, model.model_copy())
    monkeypatch.setattr(Simulation, "ensure", _ensure_by_running)
    monkeypatch.setattr(
        Simulation, "run", lambda self: setattr(self, "output_dataset", _output())
    )
    try:
        model.ensure()

        assert model.stage12_cache_outcome == CACHE_INCOMPLETE
    finally:
        _cache.clear()


def test_nothing_stored_is_a_miss(monkeypatch, tmp_path) -> None:
    model = _cached_model_reading_from(tmp_path)
    monkeypatch.setattr(Simulation, "ensure", _ensure_by_running)
    monkeypatch.setattr(
        Simulation, "run", lambda self: setattr(self, "output_dataset", _output())
    )

    model.ensure()

    assert model.stage12_cache_outcome == CACHE_MISS


class _RecalculationFailedError(Exception):
    """Stands in for an error raised while Stage 12 recalculates a cache file."""


def _load_incomplete_file(simulation: Simulation) -> None:
    simulation.output_dataset = _output(complete=False)


@pytest.mark.parametrize("failing_step", ["run", "save"])
def test_recalculation_error_carries_no_output_plan_error(
    monkeypatch, failing_step: str
) -> None:
    """An error from recalculating an incomplete file isn't chained to the check.

    The telemetry error report groups an error by the first traceback in its
    stack, so a chained output-plan error would group every recalculation
    failure under the check that found the file incomplete.
    """
    recalculation_failure = _RecalculationFailedError(f"{failing_step} failed")

    def raise_recalculation_failure(simulation: Simulation) -> None:
        raise recalculation_failure

    def recalculate_complete_output(simulation: Simulation) -> None:
        simulation.output_dataset = _output()

    model = _cached_model()
    monkeypatch.setattr(Simulation, "ensure", _load_incomplete_file)
    monkeypatch.setattr(
        Simulation,
        "run",
        raise_recalculation_failure
        if failing_step == "run"
        else recalculate_complete_output,
    )
    monkeypatch.setattr(
        Simulation,
        "save",
        raise_recalculation_failure if failing_step == "save" else lambda self: None,
    )

    with pytest.raises(_RecalculationFailedError) as raised:
        model.ensure()

    assert raised.value is recalculation_failure
    assert raised.value.__context__ is None
    assert raised.value.__cause__ is None
    assert model.stage12_cache_outcome == CACHE_INCOMPLETE


def test_preemption_during_recalculation_carries_no_output_plan_error(
    monkeypatch,
) -> None:
    """A Modal preemption during the recalculation isn't chained to the check."""

    def preempted_run(simulation: Simulation) -> None:
        raise KeyboardInterrupt

    model = _cached_model()
    monkeypatch.setattr(Simulation, "ensure", _load_incomplete_file)
    monkeypatch.setattr(Simulation, "run", preempted_run)
    monkeypatch.setattr(Simulation, "save", lambda self: None)

    with pytest.raises(KeyboardInterrupt) as raised:
        model.ensure()

    assert raised.value.__context__ is None
    assert model.stage12_cache_outcome == CACHE_INCOMPLETE
