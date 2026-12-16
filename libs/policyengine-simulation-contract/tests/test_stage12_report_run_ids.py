"""The report run and simulation runs a Stage 12 call records its outcome on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from policyengine_simulation_contract.stage12_execution import (
    ReportRunIds,
    SimulationRole,
    Stage12InvocationContext,
)
from pydantic import ValidationError

NOW = datetime(2026, 11, 3, tzinfo=UTC)
REPORT_RUN_ID = UUID("00000000-0000-0000-0000-0000000000a1")
BASELINE_RUN_ID = UUID("00000000-0000-0000-0000-0000000000b1")
REFORM_RUN_ID = UUID("00000000-0000-0000-0000-0000000000c1")
CLIFF_RESULT_ID = UUID("00000000-0000-0000-0000-0000000000f1")


def _context_fields(**overrides: Any) -> dict[str, Any]:
    return {
        "request_id": "request-1",
        "environment": "staging",
        "modal_environment": "staging",
        "worker_version": "6.12.0",
        "modal_application": "policyengine-simulation-v2-py6-12-0",
        "simulation_callable": "run_single_simulation_us",
        "version_manifest_sha256": "a" * 64,
        "bundle_manifest_sha256": "b" * 64,
        "artifact_prefix": "stage-12-runs/staging/2026/11/report",
        "created_at": NOW,
        "retention_expires_at": NOW + timedelta(days=30),
        **overrides,
    }


def _run_ids() -> ReportRunIds:
    return ReportRunIds(
        report_run_id=REPORT_RUN_ID,
        baseline_simulation_run_id=BASELINE_RUN_ID,
        reform_simulation_run_id=REFORM_RUN_ID,
    )


def test_a_context_naming_no_run_leaves_them_out_of_its_json() -> None:
    context = Stage12InvocationContext(**_context_fields())

    assert context.report_run is None
    assert "report_run" not in context.model_dump(mode="json", exclude_none=True)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        pytest.param(
            {"created_at": NOW.replace(tzinfo=None)},
            "retention timestamps must include a timezone",
            id="naive-created-at",
        ),
        pytest.param(
            {"retention_expires_at": NOW},
            "retention must be greater than zero",
            id="zero-retention",
        ),
        pytest.param(
            {"retention_expires_at": NOW + timedelta(days=30, seconds=1)},
            "retention must not exceed 30 days",
            id="long-retention",
        ),
    ],
)
def test_a_context_keeps_its_files_for_at_most_thirty_days(overrides, message) -> None:
    with pytest.raises(ValidationError, match=message):
        Stage12InvocationContext(**_context_fields(**overrides))


def test_context_carries_the_report_run_and_both_simulation_runs() -> None:
    context = Stage12InvocationContext(
        **_context_fields(report_run=_run_ids().model_dump(mode="json"))
    )

    assert context.report_run == _run_ids()
    restored = Stage12InvocationContext.model_validate(context.model_dump(mode="json"))
    assert restored.report_run == _run_ids()


def test_each_role_names_its_own_simulation_run() -> None:
    run_ids = _run_ids()

    assert run_ids.simulation_run_id(SimulationRole.BASELINE) == BASELINE_RUN_ID
    assert run_ids.simulation_run_id(SimulationRole.REFORM) == REFORM_RUN_ID
    with pytest.raises(ValueError, match="standalone"):
        run_ids.simulation_run_id(SimulationRole.STANDALONE)


@pytest.mark.parametrize(
    "repeated_ids",
    [
        {"baseline_simulation_run_id": REPORT_RUN_ID},
        {"reform_simulation_run_id": REPORT_RUN_ID},
        {
            "baseline_simulation_run_id": REPORT_RUN_ID,
            "reform_simulation_run_id": REPORT_RUN_ID,
        },
    ],
)
def test_the_report_run_must_differ_from_its_simulation_runs(repeated_ids) -> None:
    fields = {**_run_ids().model_dump(), **repeated_ids}

    with pytest.raises(ValidationError, match="differ from its simulation runs"):
        ReportRunIds(**fields)


def test_one_simulation_run_may_be_both_the_baseline_and_the_reform() -> None:
    # A report comparing a simulation with itself names that simulation's run
    # on both sides, since a simulation has one unfailed run per version set.
    run_ids = ReportRunIds(
        report_run_id=REPORT_RUN_ID,
        baseline_simulation_run_id=BASELINE_RUN_ID,
        reform_simulation_run_id=BASELINE_RUN_ID,
    )

    assert run_ids.names_one_simulation_run
    assert run_ids.simulation_run_id(SimulationRole.REFORM) == BASELINE_RUN_ID
    assert not _run_ids().names_one_simulation_run


def test_a_context_naming_an_api_v1_call_names_no_report_run() -> None:
    with pytest.raises(ValidationError, match="production function call"):
        Stage12InvocationContext(
            **_context_fields(
                production_function_call_id="fc-production",
                report_run=_run_ids().model_dump(mode="json"),
            )
        )


def test_a_workers_context_names_the_simulation_run_its_call_claims() -> None:
    context = Stage12InvocationContext(
        **_context_fields(simulation_run_id=str(BASELINE_RUN_ID))
    )

    assert context.simulation_run_id == BASELINE_RUN_ID
    assert context.report_run is None
    assert context.records_runs
    restored = Stage12InvocationContext.model_validate(context.model_dump(mode="json"))
    assert restored.simulation_run_id == BASELINE_RUN_ID


def test_only_a_context_naming_a_run_records_runs() -> None:
    unnamed = Stage12InvocationContext(**_context_fields())
    coordinator = Stage12InvocationContext(
        **_context_fields(report_run=_run_ids().model_dump(mode="json"))
    )

    assert unnamed.simulation_run_id is None
    assert not unnamed.records_runs
    assert coordinator.records_runs
    assert "simulation_run_id" not in unnamed.model_dump(mode="json", exclude_none=True)


def test_a_context_names_a_report_run_or_a_simulation_run_not_both() -> None:
    with pytest.raises(ValidationError, match="one of a report run, a simulation run"):
        Stage12InvocationContext(
            **_context_fields(
                report_run=_run_ids().model_dump(mode="json"),
                simulation_run_id=str(BASELINE_RUN_ID),
            )
        )


def test_a_cliff_workers_context_names_the_cliff_result_its_call_claims() -> None:
    context = Stage12InvocationContext(
        **_context_fields(cliff_result_id=str(CLIFF_RESULT_ID))
    )

    assert context.cliff_result_id == CLIFF_RESULT_ID
    assert (context.report_run, context.simulation_run_id) == (None, None)
    assert context.records_runs
    restored = Stage12InvocationContext.model_validate(context.model_dump(mode="json"))
    assert restored.cliff_result_id == CLIFF_RESULT_ID


@pytest.mark.parametrize(
    "named_run",
    [
        {},
        {"report_run": _run_ids().model_dump(mode="json")},
        {"simulation_run_id": str(BASELINE_RUN_ID)},
    ],
    ids=["no-run", "report-run", "simulation-run"],
)
def test_a_context_naming_no_cliff_result_keeps_its_json(named_run) -> None:
    """Workers deployed before the field refuse it, even as null (extra fields)."""
    context = Stage12InvocationContext(**_context_fields(**named_run))

    serialized = context.model_dump(mode="json")

    assert "cliff_result_id" not in serialized
    assert Stage12InvocationContext.model_validate(serialized) == context


@pytest.mark.parametrize(
    "named_run",
    [
        {"report_run": _run_ids().model_dump(mode="json")},
        {"simulation_run_id": str(BASELINE_RUN_ID)},
        {"cliff_result_id": str(CLIFF_RESULT_ID)},
    ],
    ids=["report-run", "simulation-run", "cliff-result"],
)
def test_a_context_naming_no_production_call_leaves_it_out_of_its_json(
    named_run,
) -> None:
    """Nothing reads the field any more, and E7 · 4 deletes it.

    The workers E7 · 4 deploys refuse a field they don't know, even as null,
    so the service leaves it out of every call before then. Every worker
    already deployed accepts a call without it.
    """
    context = Stage12InvocationContext(**_context_fields(**named_run))

    serialized = context.model_dump(mode="json")

    assert "production_function_call_id" not in serialized
    assert Stage12InvocationContext.model_validate(serialized) == context


@pytest.mark.parametrize(
    "named_run",
    [
        {"report_run": _run_ids().model_dump(mode="json")},
        {"simulation_run_id": str(BASELINE_RUN_ID)},
    ],
    ids=["report-run", "simulation-run"],
)
def test_a_context_naming_a_cliff_result_names_no_run(named_run) -> None:
    with pytest.raises(ValidationError, match="one of a report run, a simulation run"):
        Stage12InvocationContext(
            **_context_fields(cliff_result_id=str(CLIFF_RESULT_ID), **named_run)
        )


def test_a_context_naming_an_api_v1_call_names_no_cliff_result() -> None:
    with pytest.raises(ValidationError, match="production function call"):
        Stage12InvocationContext(
            **_context_fields(
                production_function_call_id="fc-production",
                cliff_result_id=str(CLIFF_RESULT_ID),
            )
        )


def test_a_context_naming_an_api_v1_call_names_no_simulation_run() -> None:
    with pytest.raises(ValidationError, match="production function call"):
        Stage12InvocationContext(
            **_context_fields(
                production_function_call_id="fc-production",
                simulation_run_id=str(BASELINE_RUN_ID),
            )
        )
