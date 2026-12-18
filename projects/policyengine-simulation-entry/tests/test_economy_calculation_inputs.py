"""What the coordinator or a simulation function is given to calculate a run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from economy_fixtures import STATE_DATASET, economy_manifest
from economy_service_fakes import CATALOG, report_request
from household_fixtures import NO_VERSIONS, POLICYENGINE_VERSION
from policyengine_simulation_contract.report_type import SINGLE_YEAR_REPORT_TYPE
from policyengine_simulation_contract.stage12_execution import (
    ReportAggregate,
    ReportExecutionInput,
    ReportRunIds,
    SimulationExecutionInput,
    SimulationRole,
    Stage12InvocationContext,
)
from policyengine_simulation_entry.economy_calculation_inputs import (
    CalculationScope,
    CallOrigin,
    DatasetNotInBundleError,
    bundle_dataset,
    cliff_calculation,
    report_run_calculation,
    simulation_options,
    simulation_run_calculation,
)
from policyengine_simulation_entry.economy_requests import calculation_scope
from policyengine_simulation_entry.economy_workers import economy_worker
from policyengine_simulation_entry.rerunnable_records import rerun_scope
from policyengine_simulation_persistence import EconomyRequest

REPORT_RUN_ID = UUID("00000000-0000-4000-8000-000000000001")
BASELINE_RUN_ID = UUID("00000000-0000-4000-8000-000000000002")
REFORM_RUN_ID = UUID("00000000-0000-4000-8000-000000000003")
CLIFF_RESULT_ID = UUID("00000000-0000-4000-8000-000000000004")
CREATED_AT = datetime(2026, 11, 12, 15, tzinfo=UTC)
CTC_AMOUNT = "gov.irs.credits.ctc.amount.base[0].amount"
REFORM = {CTC_AMOUNT: {"2026-01-01.2200-12-31": 3_000}}
ORIGIN = CallOrigin(
    environment="staging",
    modal_environment="staging",
    request_id="observed-request",
    created_at=CREATED_AT,
)
RUN_IDS = ReportRunIds(
    report_run_id=REPORT_RUN_ID,
    baseline_simulation_run_id=BASELINE_RUN_ID,
    reform_simulation_run_id=REFORM_RUN_ID,
)


def _worker():
    return economy_worker(economy_manifest(), "us", NO_VERSIONS)


def _scope(**changes) -> CalculationScope:
    values = {
        "country": "us",
        "region_code": "state/ca",
        "dataset": STATE_DATASET,
        "year": 2026,
        "options": {"spm": {"geography_kind": "national"}},
    }
    return CalculationScope(**{**values, **changes})


def test_the_bundle_dataset_is_the_one_the_catalog_dataset_names() -> None:
    worker = _worker()

    assert bundle_dataset(worker, STATE_DATASET.identity) == STATE_DATASET
    with pytest.raises(DatasetNotInBundleError, match="enhanced_cps_2024"):
        bundle_dataset(worker, "enhanced_cps_2024")


def test_the_options_hold_only_the_spm_selection_given() -> None:
    # Cliffs are each simulation run's own calculation (C1 · 24's answer
    # 4b), so the coordinator and simulation functions never plan them.
    assert simulation_options(spm=None) == {}
    assert simulation_options(spm={"geography_kind": "national"}) == {
        "spm": {"geography_kind": "national"}
    }


def test_a_report_asking_for_cliffs_calculates_with_its_spm_selection_alone() -> None:
    request = report_request(include_cliffs=True)

    scope = calculation_scope(
        request, _worker(), CATALOG, spm=request.options().get("spm")
    )

    assert scope.options == {"spm": {"geography_kind": "national"}}


def test_a_stored_reports_cliff_option_never_reaches_the_calculation() -> None:
    """A report stored before C1 · 27 kept its request's ``include_cliffs``."""
    worker = _worker()
    stored_request = EconomyRequest(
        country="us",
        policyengine_version=worker.policyengine_version,
        region_code=CATALOG.region.code,
        dataset_name=CATALOG.dataset.name,
        year=2026,
    )

    scope = rerun_scope(
        "us",
        stored_request,
        worker,
        CATALOG,
        options={"include_cliffs": True, "spm": {"geography_kind": "national"}},
    )

    assert scope.options == {"spm": {"geography_kind": "national"}}


def test_a_report_run_is_named_by_its_run_ids_with_no_evaluation_record() -> None:
    worker = _worker()

    calculation = report_run_calculation(
        worker,
        _scope(),
        ORIGIN,
        run_ids=RUN_IDS,
        baseline_policy={},
        reform_policy=REFORM,
        report_type=SINGLE_YEAR_REPORT_TYPE,
    )

    report = ReportExecutionInput.model_validate(calculation.payload)
    assert report.evaluation_id == REPORT_RUN_ID
    assert report.requested_aggregates == tuple(ReportAggregate)
    for side, role, run_id, policy in (
        (report.baseline, SimulationRole.BASELINE, BASELINE_RUN_ID, {}),
        (report.reform, SimulationRole.REFORM, REFORM_RUN_ID, REFORM),
    ):
        assert (side.role, side.simulation_execution_id, side.policy) == (
            role,
            run_id,
            policy,
        )
        assert side.evaluation_id == REPORT_RUN_ID
        assert side.year == 2026
        assert (side.geography.country, side.geography.region) == ("us", "state/ca")
        assert side.options == {"spm": {"geography_kind": "national"}}
        assert side.population.artifact.uri == STATE_DATASET.uri
        assert side.population.artifact.content_sha256 == STATE_DATASET.sha256
        assert side.bundle.policyengine_version == POLICYENGINE_VERSION
        assert side.bundle.country_package_version == "2.2.1"
        assert side.bundle.dataset.identity == STATE_DATASET.identity
        assert side.bundle.dataset.artifact_revision == "acs-local-revision"
        assert side.bundle.bundle_manifest_sha256 == worker.bundle_manifest_sha256

    context = Stage12InvocationContext.model_validate(calculation.context)
    assert context.report_run == RUN_IDS
    assert context.simulation_run_id is None
    # Workers that no longer know the field refuse it, even as null.
    assert "production_function_call_id" not in calculation.context
    assert (context.environment, context.modal_environment, context.request_id) == (
        "staging",
        "staging",
        "observed-request",
    )
    assert context.worker_version == worker.version
    assert context.modal_application == worker.application_name
    assert context.simulation_callable == "run_single_simulation_us"
    assert context.version_manifest_sha256 == worker.version_manifest_sha256
    assert context.artifact_prefix == f"stage-12-runs/staging/2026/11/{REPORT_RUN_ID}"
    assert context.retention_expires_at - context.created_at == timedelta(days=30)


def test_the_contexts_the_service_sends_name_no_cliff_result() -> None:
    """A v2 application deployed before cliff results refuses the field, even null."""
    worker = _worker()
    report = report_run_calculation(
        worker,
        _scope(),
        ORIGIN,
        run_ids=RUN_IDS,
        baseline_policy={},
        reform_policy=REFORM,
        report_type=SINGLE_YEAR_REPORT_TYPE,
    )
    standalone = simulation_run_calculation(
        worker,
        _scope(options={}),
        ORIGIN,
        simulation_run_id=BASELINE_RUN_ID,
        policy=REFORM,
    )

    assert "cliff_result_id" not in report.context
    assert "cliff_result_id" not in standalone.context


def test_a_standalone_run_is_named_in_its_functions_context() -> None:
    worker = _worker()

    calculation = simulation_run_calculation(
        worker,
        _scope(options={}),
        ORIGIN,
        simulation_run_id=BASELINE_RUN_ID,
        policy=REFORM,
    )

    simulation = SimulationExecutionInput.model_validate(calculation.payload)
    assert simulation.role is SimulationRole.STANDALONE
    assert simulation.simulation_execution_id == BASELINE_RUN_ID
    assert simulation.evaluation_id == BASELINE_RUN_ID
    assert simulation.policy == REFORM
    context = Stage12InvocationContext.model_validate(calculation.context)
    assert context.simulation_run_id == BASELINE_RUN_ID
    assert context.report_run is None
    assert context.records_runs
    assert calculation.context["artifact_prefix"] == (
        f"stage-12-runs/staging/2026/11/{BASELINE_RUN_ID}"
    )


def test_a_cliff_calculation_names_its_cliff_result_and_its_runs_own_input() -> None:
    """C1 · 38's entry point: the simulation function, in its cliff mode.

    The payload is the simulation run's own, as a standalone run's, whichever
    report named it; the context names the cliff result alone, under the
    run's artifact prefix.
    """
    worker = _worker()

    calculation = cliff_calculation(
        worker,
        _scope(options={"spm": {"geography_kind": "national"}}),
        ORIGIN,
        simulation_run_id=REFORM_RUN_ID,
        cliff_result_id=CLIFF_RESULT_ID,
        policy=REFORM,
    )

    simulation = SimulationExecutionInput.model_validate(calculation.payload)
    assert simulation.role is SimulationRole.STANDALONE
    assert simulation.simulation_execution_id == REFORM_RUN_ID
    assert simulation.evaluation_id == REFORM_RUN_ID
    assert simulation.policy == REFORM
    assert simulation.options == {"spm": {"geography_kind": "national"}}
    assert (simulation.geography.country, simulation.geography.region) == (
        "us",
        "state/ca",
    )
    context = Stage12InvocationContext.model_validate(calculation.context)
    assert context.cliff_result_id == CLIFF_RESULT_ID
    assert (context.simulation_run_id, context.report_run) == (None, None)
    assert context.simulation_callable == "run_single_simulation_us"
    assert context.artifact_prefix == f"stage-12-runs/staging/2026/11/{REFORM_RUN_ID}"
