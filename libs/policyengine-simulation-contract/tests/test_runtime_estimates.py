"""The runtime estimate table the estimates app writes and the gateway reads."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from policyengine_simulation_contract import runtime_estimates_state
from policyengine_simulation_contract.job_progress import JobExecution, JobStage
from policyengine_simulation_contract.runtime_estimates import (
    MINIMUM_RUNS_PER_ESTIMATE,
    RUNTIME_ESTIMATE_TABLE_KEY,
    RUNTIME_ESTIMATE_TABLE_MAXIMUM_AGE,
    RUNTIME_ESTIMATES_DICT_NAME,
    DurationEstimate,
    RuntimeEstimate,
    RuntimeEstimateTable,
)
from policyengine_simulation_contract.runtime_estimates_state import (
    get_runtime_estimate_table,
    put_runtime_estimate_table,
)
from pydantic import ValidationError

COMPUTED_AT = datetime(2026, 11, 28, 4, 20, tzinfo=UTC)


@pytest.fixture
def stored_dicts(monkeypatch) -> dict[str, dict]:
    """Replace Modal's Dicts in the state module with in-memory ones, by name."""
    dicts_by_name: dict[str, dict] = {}

    class InMemoryModalDict:
        @staticmethod
        def from_name(name: str, *, create_if_missing: bool = False) -> dict:
            if create_if_missing:
                dicts_by_name.setdefault(name, {})
            return dicts_by_name[name]

    class InMemoryModal:
        Dict = InMemoryModalDict

    monkeypatch.setattr(runtime_estimates_state, "modal", InMemoryModal)
    return dicts_by_name


def _duration(median: float = 60.0, p90: float = 90.0, samples: int = 25):
    return DurationEstimate(
        median_seconds=median, p90_seconds=p90, sample_count=samples
    )


def _estimate(
    *,
    country: str = "us",
    region_type: str | None = "state",
    run_type: JobExecution = JobExecution.MONOLITHIC,
    total_median: float = 60.0,
    includes_queue_time: bool = False,
) -> RuntimeEstimate:
    stages = {
        JobStage.LOADING_DATA: _duration(20.0, 30.0),
        JobStage.BASELINE: _duration(35.0, 50.0),
        JobStage.OUTPUTS: _duration(1.0, 2.0),
    }
    if includes_queue_time:
        stages[JobStage.QUEUED] = _duration(4.0, 9.0)
    return RuntimeEstimate(
        country=country,
        region_type=region_type,
        run_type=run_type,
        includes_queue_time=includes_queue_time,
        total=_duration(total_median, total_median * 1.5),
        stages=stages,
    )


def _table(*estimates: RuntimeEstimate) -> RuntimeEstimateTable:
    return RuntimeEstimateTable(
        computed_at=COMPUTED_AT,
        window_start=COMPUTED_AT - timedelta(days=30),
        window_end=COMPUTED_AT,
        estimates=estimates,
    )


def test_the_table_is_stored_in_one_entry_of_its_own_dict(stored_dicts) -> None:
    table = _table(_estimate(), _estimate(region_type=None, total_median=70.0))

    put_runtime_estimate_table(table)

    assert RUNTIME_ESTIMATES_DICT_NAME == "simulation-api-runtime-estimates"
    stored = stored_dicts[RUNTIME_ESTIMATES_DICT_NAME]
    assert list(stored) == [RUNTIME_ESTIMATE_TABLE_KEY]
    assert stored[RUNTIME_ESTIMATE_TABLE_KEY]["schema_version"] == 1
    assert stored[RUNTIME_ESTIMATE_TABLE_KEY]["computed_at"] == "2026-11-28T04:20:00Z"
    assert get_runtime_estimate_table() == table


def test_no_stored_table_reads_as_none(stored_dicts) -> None:
    stored_dicts[RUNTIME_ESTIMATES_DICT_NAME] = {}

    assert get_runtime_estimate_table() is None


def test_an_invalid_stored_table_is_refused(stored_dicts) -> None:
    stored_dicts[RUNTIME_ESTIMATES_DICT_NAME] = {
        RUNTIME_ESTIMATE_TABLE_KEY: {"schema_version": 2}
    }

    with pytest.raises(ValidationError):
        get_runtime_estimate_table()


def test_a_kind_with_its_own_estimate_gets_it() -> None:
    state = _estimate(region_type="state", total_median=60.0)
    country = _estimate(region_type=None, total_median=70.0)

    found = _table(country, state).estimate_for(
        country="us", region_type="state", run_type=JobExecution.MONOLITHIC
    )

    assert found == state


def test_a_kind_with_too_few_runs_gets_the_countrys_figures() -> None:
    """A region type listed nowhere had fewer runs than the minimum, or none."""
    country = _estimate(region_type=None, total_median=70.0)
    table = _table(_estimate(region_type="state"), country)

    for region_type in ("place", "congressional_district", None):
        assert (
            table.estimate_for(
                country="us",
                region_type=region_type,
                run_type=JobExecution.MONOLITHIC,
            )
            == country
        )


def test_a_kind_whose_country_has_too_few_runs_gets_no_estimate() -> None:
    table = _table(_estimate(region_type=None), _estimate(region_type="state"))

    assert (
        table.estimate_for(
            country="us", region_type="national", run_type=JobExecution.SEGMENTED
        )
        is None
    )
    assert (
        table.estimate_for(
            country="uk", region_type="national", run_type=JobExecution.MONOLITHIC
        )
        is None
    )


def test_a_table_is_current_for_three_days() -> None:
    table = _table(_estimate())

    assert timedelta(days=3) == RUNTIME_ESTIMATE_TABLE_MAXIMUM_AGE
    assert table.is_current(now=COMPUTED_AT + timedelta(days=3))
    assert not table.is_current(now=COMPUTED_AT + timedelta(days=3, seconds=1))


def test_an_estimate_from_fewer_runs_than_the_minimum_is_refused() -> None:
    assert MINIMUM_RUNS_PER_ESTIMATE == 20

    with pytest.raises(ValidationError):
        _duration(samples=MINIMUM_RUNS_PER_ESTIMATE - 1)


def test_a_ninetieth_percentile_below_the_median_is_refused() -> None:
    with pytest.raises(ValidationError):
        _duration(median=60.0, p90=59.0)


def test_a_queued_stage_is_given_exactly_when_the_total_includes_queue_time() -> None:
    with_queue = _estimate(includes_queue_time=True).model_dump()
    without_queue = _estimate(includes_queue_time=False).model_dump()

    with pytest.raises(ValidationError):
        RuntimeEstimate.model_validate({**with_queue, "includes_queue_time": False})
    with pytest.raises(ValidationError):
        RuntimeEstimate.model_validate({**without_queue, "includes_queue_time": True})


def test_a_stage_measured_in_more_runs_than_the_total_is_refused() -> None:
    estimate = _estimate()

    with pytest.raises(ValidationError):
        RuntimeEstimate.model_validate(
            {
                **estimate.model_dump(),
                "stages": {JobStage.BASELINE: _duration(samples=26)},
            }
        )


def test_two_estimates_for_one_kind_are_refused() -> None:
    with pytest.raises(ValidationError):
        _table(_estimate(total_median=60.0), _estimate(total_median=61.0))


def test_a_window_that_ends_before_it_starts_is_refused() -> None:
    with pytest.raises(ValidationError):
        RuntimeEstimateTable(
            computed_at=COMPUTED_AT,
            window_start=COMPUTED_AT,
            window_end=COMPUTED_AT - timedelta(days=30),
            estimates=(_estimate(),),
        )
