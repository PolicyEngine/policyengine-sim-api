"""Unit tests for the prebuilt cache precompute's state baselines.

Planning, ordering and the determinism check of the baselines computed on
each state's year file, next to the group baselines.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from policyengine_simulation_executor import simulation_runtime
from policyengine_simulation_executor.prebuilt_cache import (
    precompute,
    precompute_baselines,
)
from policyengine_simulation_executor.prebuilt_cache.models import (
    BaselinePlanEntry,
    CacheObject,
)
from policyengine_simulation_executor.run_execution import (
    simulation as simulation_module,
)
from policyengine_simulation_executor.run_execution.simulation import (
    SimulationCalculation,
)
from pydantic import ValidationError
from test_prebuilt_cache_precompute import (
    _FakeClient,
    _frames,
    _plan,
    _plan_with_state_baselines,
    _state_baseline_entry,
    _state_run_handles,
    _use_store,
)


def test_precompute_starts_state_baselines_once_the_state_files_are_built() -> None:
    events = []
    plan = _plan_with_state_baselines()
    handles = _state_run_handles(events, plan)

    precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    spawned = [
        call[1]["region_codes"] for call in handles["compute_baseline"].spawn_calls
    ]
    baseline_spawns = [
        position for position, event in enumerate(events) if event == "spawn:baseline"
    ]
    state_gets = [
        position for position, event in enumerate(events) if event == "get:state"
    ]
    # The 60 group baselines start before the state builds finish; each state
    # baseline starts after every state build has finished.
    assert spawned[:60] == [
        entry.region_codes for entry in plan.baselines if entry.level == "state_group"
    ]
    assert spawned[60:] == [
        entry.region_codes for entry in plan.baselines if entry.level == "state"
    ]
    assert baseline_spawns[59] < state_gets[0]
    assert state_gets[-1] < baseline_spawns[60]
    assert len(state_gets) == len(plan.state_datasets)


def test_precompute_checks_the_first_computed_baseline_of_each_level() -> None:
    events = []
    plan = _plan_with_state_baselines()
    handles = _state_run_handles(events, plan)

    precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    first_state = next(entry for entry in plan.baselines if entry.level == "state")
    assert first_state.region_codes == ("state/ut",)
    assert handles["verify_determinism"].remote_calls == [
        (
            "cache-bucket",
            plan.model_dump(),
            [plan.baselines[0].model_dump(), first_state.model_dump()],
        )
    ]


def test_precompute_with_only_state_baselines_to_compute_also_checks_a_group() -> None:
    events = []
    plan = _plan_with_state_baselines(groups_exist=True)
    handles = _state_run_handles(events, plan)

    precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    state_baselines = [entry for entry in plan.baselines if entry.level == "state"]
    assert [
        call[1]["region_codes"] for call in handles["compute_baseline"].spawn_calls
    ] == [entry.region_codes for entry in state_baselines]
    # The group level computed nothing, so its first planned baseline stands
    # in: the new determinism record covers the groups too.
    assert handles["verify_determinism"].remote_calls == [
        (
            "cache-bucket",
            plan.model_dump(),
            [plan.baselines[0].model_dump(), state_baselines[0].model_dump()],
        )
    ]


def test_precompute_with_only_group_baselines_to_compute_also_checks_a_state() -> None:
    events = []
    plan = _plan_with_state_baselines(states_exist=True)
    first_group, *later_baselines = plan.baselines
    plan = plan.model_copy(
        update={
            "baselines": (
                first_group.model_copy(update={"exists": True}),
                *later_baselines,
            )
        }
    )
    handles = _state_run_handles(events, plan)

    precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    first_computed_group = plan.baselines[1]
    first_state = next(entry for entry in plan.baselines if entry.level == "state")
    assert first_computed_group.level == "state_group"
    assert handles["verify_determinism"].remote_calls == [
        (
            "cache-bucket",
            plan.model_dump(),
            [first_computed_group.model_dump(), first_state.model_dump()],
        )
    ]


def test_the_first_deploy_computes_only_the_state_baselines_on_stored_files() -> None:
    # The first deploy after state baselines are added: every year file, group
    # baseline and state year file is stored; only the state baselines are not.
    events = []
    plan = _plan_with_state_baselines(groups_exist=True)
    plan = plan.model_copy(
        update={
            "state_datasets": tuple(
                entry.model_copy(update={"exists": True})
                for entry in plan.state_datasets
            )
        }
    )
    handles = _state_run_handles(events, plan)

    digest = precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    state_baselines = [entry for entry in plan.baselines if entry.level == "state"]
    assert handles["build_dataset"].spawn_calls == []
    assert handles["build_state_datasets"].spawn_calls == []
    assert handles["split_state_sources"].spawn_calls == [("cache-bucket",)]
    assert [
        call[1]["region_codes"] for call in handles["compute_baseline"].spawn_calls
    ] == [entry.region_codes for entry in state_baselines]
    assert handles["verify_determinism"].remote_calls == [
        (
            "cache-bucket",
            plan.model_dump(),
            [plan.baselines[0].model_dump(), state_baselines[0].model_dump()],
        )
    ]
    assert handles["publish_manifest"].remote_calls == [
        ("cache-bucket", plan.model_dump())
    ]
    assert digest == "manifest-digest"


def test_an_unverified_stored_plan_checks_a_baseline_of_each_level() -> None:
    events = []
    plan = _plan_with_state_baselines(groups_exist=True, states_exist=True)
    handles = _state_run_handles(events, plan)

    precompute.run_precompute(
        "cache-bucket",
        functions=precompute.CachePrecomputeFunctions(**handles),
        echo=lambda _line: None,
    )

    first_state = next(entry for entry in plan.baselines if entry.level == "state")
    assert handles["compute_baseline"].spawn_calls == []
    assert handles["verify_determinism"].remote_calls == [
        (
            "cache-bucket",
            plan.model_dump(),
            [plan.baselines[0].model_dump(), first_state.model_dump()],
        )
    ]


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"level": "state", "segment_index": 0}, id="state-with-a-segment"),
        pytest.param({"level": "state", "state_code": None}, id="state-without-a-code"),
        pytest.param(
            {"level": "state", "region_codes": ("state/ut", "state/wy")},
            id="state-with-two-regions",
        ),
        pytest.param(
            {"level": "state_group", "segment_index": None, "state_code": None},
            id="group-without-a-segment",
        ),
        pytest.param(
            {"level": "state_group", "segment_index": 0}, id="group-with-a-code"
        ),
    ],
)
def test_a_baseline_entry_has_the_fields_of_its_level(fields) -> None:
    entry = _state_baseline_entry(2026, "UT", exists=False).model_dump()

    with pytest.raises(ValidationError):
        BaselinePlanEntry.model_validate({**entry, **fields})


def test_manifest_lists_state_baselines_last_under_their_own_type() -> None:
    plan = _plan_with_state_baselines(groups_exist=True, states_exist=True)
    store = SimpleNamespace(
        describe=lambda path: CacheObject(
            path=path, content_sha256="f" * 64, size_bytes=123
        )
    )

    manifest = precompute.build_manifest(plan, store)

    state_baselines = [entry for entry in plan.baselines if entry.level == "state"]
    assert [artifact.type for artifact in manifest.artifacts] == (
        ["dataset"] * 3
        + ["baseline"] * 60
        + ["state_dataset"] * len(plan.state_datasets)
        + ["state_baseline"] * len(state_baselines)
    )
    assert [
        artifact.model_dump()
        for artifact in manifest.artifacts
        if artifact.type == "state_baseline"
    ] == [
        {
            "type": "state_baseline",
            "path": entry.path,
            "filename": entry.filename,
            "folder": entry.folder,
            "state_code": entry.state_code,
            "region": entry.region_codes[0],
            "year": entry.year,
            "identity_digest": entry.digest,
            "content_sha256": "f" * 64,
            "size_bytes": 123,
        }
        for entry in state_baselines
    ]


def test_manifest_with_state_baselines_round_trips_its_wire_shape() -> None:
    from policyengine_simulation_executor.prebuilt_cache.models import CacheManifest

    store = SimpleNamespace(
        describe=lambda path: CacheObject(
            path=path, content_sha256="f" * 64, size_bytes=123
        )
    )
    payload = precompute.build_manifest(
        _plan_with_state_baselines(groups_exist=True, states_exist=True), store
    ).canonical_payload()

    assert CacheManifest.model_validate(payload).canonical_payload() == payload


def _use_determinism_by_region(monkeypatch, tmp_path, fresh_age_by_region) -> None:
    """Load every stored baseline as a hit at age 30; recalculate at the given age."""
    monkeypatch.setattr(simulation_runtime, "resolve_data_folder", lambda: tmp_path)
    monkeypatch.setattr(precompute_baselines, "_ensure_year_file", lambda *_: None)
    monkeypatch.setattr(
        precompute_baselines,
        "scoped_planned_simulation",
        lambda _year, group, *, reform=False, country: (
            "reform" if reform else "baseline",
            "+".join(group),
        ),
    )
    monkeypatch.setattr(
        precompute_baselines,
        "state_planned_simulation",
        lambda _year, region, *, reform=False, country: (
            "reform" if reform else "baseline",
            region,
        ),
    )

    def calculate(planned):
        side, region = planned
        if side == "baseline":
            return SimulationCalculation(frames=_frames(30), cache_outcome="hit")
        return SimulationCalculation(
            frames=_frames(fresh_age_by_region.get(region, 30))
        )

    monkeypatch.setattr(simulation_module, "calculate_simulation_frames", calculate)


def _store_probes_locally(tmp_path, probes) -> None:
    for probe in probes:
        (tmp_path / probe.folder).mkdir(parents=True, exist_ok=True)
        (tmp_path / probe.folder / probe.filename).write_bytes(b"h5")


@pytest.mark.parametrize("state_matches", [True, False])
def test_determinism_check_records_a_pass_only_when_every_probe_matches(
    monkeypatch, tmp_path, *, state_matches: bool
) -> None:
    client = _FakeClient()
    _use_store(monkeypatch, client)
    plan = _plan_with_state_baselines(groups_exist=True, states_exist=True)
    group_probe = plan.baselines[0]
    state_probe = next(entry for entry in plan.baselines if entry.level == "state")
    _store_probes_locally(tmp_path, (group_probe, state_probe))
    _use_determinism_by_region(
        monkeypatch, tmp_path, {} if state_matches else {"state/ut": 31}
    )

    verdict = precompute.verify_determinism_impl(
        "cache-bucket", plan, group_probe, state_probe
    )

    assert verdict.equal is state_matches
    assert verdict.differences == (
        () if state_matches else ("2026 state/ut: person.age: values differ",)
    )
    record_path = precompute.determinism_record_path(plan.baselines)
    assert (record_path in client.objects) is state_matches


def test_determinism_check_recalculates_a_state_on_its_own_request(
    monkeypatch, tmp_path
) -> None:
    client = _FakeClient()
    _use_store(monkeypatch, client)
    plan = _plan_with_state_baselines(groups_exist=True, states_exist=True)
    state_probe = next(entry for entry in plan.baselines if entry.level == "state")
    _store_probes_locally(tmp_path, (state_probe,))
    _use_determinism_by_region(monkeypatch, tmp_path, {})
    calculated = []
    calculate = simulation_module.calculate_simulation_frames

    def recording(planned):
        calculated.append(planned)
        return calculate(planned)

    monkeypatch.setattr(simulation_module, "calculate_simulation_frames", recording)

    verdict = precompute.verify_determinism_impl("cache-bucket", plan, state_probe)

    assert verdict.equal is True
    assert calculated == [("baseline", "state/ut"), ("reform", "state/ut")]


def test_determinism_check_needs_a_probe() -> None:
    plan = _plan(exists=True, verified=False)

    with pytest.raises(RuntimeError, match=r"^API v2 determinism check has no probe$"):
        precompute.verify_determinism_impl("cache-bucket", plan)
