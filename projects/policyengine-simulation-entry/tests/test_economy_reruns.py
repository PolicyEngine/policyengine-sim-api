"""Re-running stored economy reports and simulations; the store and Modal are faked."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import UUID

import pytest
from economy_rerun_fakes import (
    BASELINE_SIMULATION_ID,
    REFORM_SIMULATION_ID,
    REPORT_ID,
    SIMULATION_ID,
    STORED_OPTIONS,
    STORED_REPORT,
    STORED_SIMULATION,
    STORED_WINDOW,
    WINDOW_SIMULATION_IDS,
    FakeRerunStore,
    rerun_service,
)
from economy_service_fakes import (
    CATALOG,
    REFORM,
    FakeCaller,
)
from household_fixtures import POLICYENGINE_VERSION
from policyengine_simulation_contract.run_contracts import (
    ReportExecutionInput,
    ReportRunIds,
    RunCallContext,
    SimulationExecutionInput,
)
from policyengine_simulation_entry.economy_api_models import (
    ReportRerunRequest,
    SimulationRerunRequest,
)
from policyengine_simulation_entry.economy_submission_errors import (
    EconomyRecordNotFoundError,
    EconomyRerunConflictError,
    EconomySubmissionOutcomeUnknownError,
    EconomySubmissionRefusedError,
    EconomySubmissionUnavailableError,
    EconomySubmissionUnprocessableError,
)
from policyengine_simulation_persistence import (
    CatalogDataset,
    DynamicWithoutValuesError,
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    FoundBudgetWindow,
    FoundReportRun,
    FoundSide,
    FoundSimulationRun,
    FoundWindowRun,
    FoundWindowYear,
    MissingPolicyParametersError,
    NewReportRerun,
    NewSimulationRerun,
    ReportRunStatus,
    ReportSideError,
    RerunRecordDeletedError,
    RerunSide,
    RunVersions,
    SharedRowNotSettledError,
    SimulationStatus,
    UnknownRegionError,
)
from sqlalchemy.exc import OperationalError
from test_budget_window_submissions import FakeAdvancer

DATABASE_ERROR = OperationalError("SELECT 1", {}, Exception("server closed"))
VERSIONS = RunVersions(
    country_package_version="2.2.1", policyengine_version=POLICYENGINE_VERSION
)
OBSERVED = {"observability_id": "observed"}


def _rerun_report(service, request: ReportRerunRequest | None = None):
    return asyncio.run(
        service.rerun_report(
            REPORT_ID,
            request or ReportRerunRequest(),
            request_id="observed",
            observability_context=OBSERVED,
        )
    )


def _rerun_simulation(service, simulation_id: UUID = SIMULATION_ID):
    return asyncio.run(
        service.rerun_simulation(
            simulation_id,
            SimulationRerunRequest(),
            request_id="observed",
            observability_context=OBSERVED,
        )
    )


def test_a_report_with_no_keys_is_rerun_as_forced_runs_on_the_current_versions() -> (
    None
):
    """Interim answer B: its simulations' runs may have report-dependent plans."""
    store = FakeRerunStore()
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    ((request, (baseline, reform)),) = store.rerun_reads
    assert (request.country, request.policyengine_version, request.year) == (
        "us",
        POLICYENGINE_VERSION,
        2026,
    )
    assert (request.region_code, request.dataset_name) == ("us", "populace_us_2024")
    assert (baseline, reform) == (STORED_REPORT.baseline, STORED_REPORT.reform)
    # Extra runs, marked forced, which nothing joins and no index refuses.
    assert store.report_reruns == [
        NewReportRerun(
            report_id=REPORT_ID,
            run_id=UUID(int=1),
            population=CATALOG.population(2026),
            versions=VERSIONS,
            baseline=RerunSide(
                simulation_id=BASELINE_SIMULATION_ID,
                simulation_run_id=UUID(int=2),
            ),
            reform=RerunSide(
                simulation_id=REFORM_SIMULATION_ID,
                simulation_run_id=UUID(int=3),
            ),
            forced=True,
        )
    ]
    ((_, payload, context, observed),) = caller.report_runs
    assert observed == OBSERVED
    report = ReportExecutionInput.model_validate(payload)
    assert report.evaluation_id == UUID(int=1)
    assert report.baseline.simulation_execution_id == UUID(int=2)
    assert (report.reform.simulation_execution_id, report.reform.policy) == (
        UUID(int=3),
        REFORM,
    )
    assert report.reform.options == {"spm": STORED_OPTIONS["spm"]}
    assert RunCallContext.model_validate(context).report_run == ReportRunIds(
        report_run_id=UUID(int=1),
        baseline_simulation_run_id=UUID(int=2),
        reform_simulation_run_id=UUID(int=3),
    )
    assert store.recorded_calls == [(UUID(int=1), "fc-coordinator")]
    assert rerun.model_dump() == {
        "report_id": REPORT_ID,
        "report_run_id": UUID(int=1),
        "status": ReportRunStatus.PENDING,
        "baseline_simulation_id": BASELINE_SIMULATION_ID,
        "baseline_simulation_run_id": UUID(int=2),
        "baseline_reused": False,
        "reform_simulation_id": REFORM_SIMULATION_ID,
        "reform_simulation_run_id": UUID(int=3),
        "reform_reused": False,
    }


def test_a_report_rerun_is_started_as_a_single_year_report() -> None:
    """Its request names no report type, which the coordinator reads as single-year."""
    store = FakeRerunStore()
    caller = FakeCaller()

    _rerun_report(rerun_service(store, caller=caller))

    ((_, payload, _, _),) = caller.report_runs
    assert "report_type" not in payload
    report = ReportExecutionInput.model_validate(payload)
    assert getattr(report, "report_type", None) == "single_year"


def test_a_forced_rerun_recalculates_both_simulations() -> None:
    store = FakeRerunStore()

    rerun = _rerun_report(rerun_service(store), ReportRerunRequest(force=True))

    (created,) = store.report_reruns
    # An extra run, marked forced, which nothing joins (answer 3).
    assert created.forced is True
    assert created.new_simulation_run_ids == (UUID(int=2), UUID(int=3))
    assert created.baseline.simulation_id == BASELINE_SIMULATION_ID
    assert (rerun.baseline_reused, rerun.reform_reused) == (False, False)


@pytest.mark.parametrize(
    "status",
    [ReportRunStatus.PENDING, ReportRunStatus.RUNNING, ReportRunStatus.SUCCEEDED],
)
def test_a_report_rerun_joining_a_run_answers_it_and_starts_no_call(
    status: ReportRunStatus,
) -> None:
    """Answer 3: a run under way, or one that succeeded on these versions.

    Only a keyed report's re-run joins a run (interim answer B).
    """
    joined = FoundReportRun(
        id=UUID(int=90),
        inserted=False,
        status=status,
        baseline_simulation_run_id=UUID(int=91),
        reform_simulation_run_id=UUID(int=92),
    )
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        joined_report_run=joined,
    )
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    assert caller.report_runs == []
    assert store.recorded_calls == []
    assert store.failed_runs == []
    assert rerun.model_dump() == {
        "report_id": REPORT_ID,
        "report_run_id": UUID(int=90),
        "status": status,
        "baseline_simulation_id": BASELINE_SIMULATION_ID,
        "baseline_simulation_run_id": UUID(int=91),
        "baseline_reused": True,
        "reform_simulation_id": REFORM_SIMULATION_ID,
        "reform_simulation_run_id": UUID(int=92),
        "reform_reused": True,
    }


def test_a_keyed_reports_rerun_has_each_side_join_its_run_on_the_versions() -> None:
    """Answers 4 and 5: a side joins its simulation's unfailed run, in any state."""
    joined_baseline_run = UUID(int=77)
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        joined_side_runs={"baseline": joined_baseline_run},
    )
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    (created,) = store.report_reruns
    assert created.forced is False
    payload = ReportExecutionInput.model_validate(caller.report_runs[0][1])
    assert payload.baseline.simulation_execution_id == joined_baseline_run
    assert payload.reform.simulation_execution_id == created.reform.simulation_run_id
    assert (rerun.baseline_simulation_run_id, rerun.baseline_reused) == (
        joined_baseline_run,
        True,
    )
    assert (rerun.reform_simulation_run_id, rerun.reform_reused) == (
        created.reform.simulation_run_id,
        False,
    )


def test_a_keyed_rerun_with_one_simulation_on_both_sides_reuses_neither() -> None:
    """Review round 4: the one run this re-run inserted is named on both sides."""
    store = FakeRerunStore(
        report_definition=replace(
            STORED_REPORT,
            keyed=True,
            reform=STORED_REPORT.baseline,
        ),
        one_run_on_both_sides=True,
    )
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    (created,) = store.report_reruns
    assert rerun.baseline_simulation_run_id == rerun.reform_simulation_run_id
    assert rerun.baseline_simulation_run_id == created.baseline.simulation_run_id
    assert (rerun.baseline_reused, rerun.reform_reused) == (False, False)


def test_a_keyed_reports_forced_rerun_joins_nothing() -> None:
    """Answer 3: a forced run is an extra run, on new runs of both sides."""
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        joined_report_run=FoundReportRun(
            id=UUID(int=90),
            inserted=False,
            status=ReportRunStatus.SUCCEEDED,
            baseline_simulation_run_id=UUID(int=91),
            reform_simulation_run_id=UUID(int=92),
        ),
    )
    caller = FakeCaller()

    rerun = _rerun_report(
        rerun_service(store, caller=caller), ReportRerunRequest(force=True)
    )

    (created,) = store.report_reruns
    assert created.forced is True
    assert created.new_simulation_run_ids == (UUID(int=2), UUID(int=3))
    assert rerun.report_run_id == UUID(int=1)
    assert (rerun.baseline_reused, rerun.reform_reused) == (False, False)
    assert len(caller.report_runs) == 1


def test_a_keyed_reports_refused_rerun_fails_only_the_report_run() -> None:
    """Its simulation runs may already be another report run's."""
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, keyed=True))

    with pytest.raises(EconomySubmissionUnavailableError):
        _rerun_report(
            rerun_service(store, caller=FakeCaller(failure=ConnectionError("no")))
        )

    ((run_id, simulation_run_ids, _message),) = store.failed_runs
    assert run_id == store.report_reruns[0].run_id
    assert simulation_run_ids == ()


def test_an_unknown_report_or_simulation_is_not_found() -> None:
    store = FakeRerunStore(report_definition=None, simulation_definition=None)
    service = rerun_service(store)

    with pytest.raises(EconomyRecordNotFoundError) as report:
        _rerun_report(service)
    with pytest.raises(EconomyRecordNotFoundError) as simulation:
        _rerun_simulation(service)

    assert (report.value.record, simulation.value.record) == ("report", "simulation")


def test_a_report_kind_the_service_does_not_rerun_is_refused() -> None:
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, kind="unsupported"))
    caller = FakeCaller()

    with pytest.raises(EconomyRerunConflictError) as refused:
        _rerun_report(rerun_service(store, caller=caller))

    assert refused.value.code == "rerun_not_supported"
    assert "this type of" in refused.value.detail
    assert (store.rerun_reads, caller.report_runs) == ([], [])


@pytest.mark.parametrize(
    ("missing", "named"),
    [
        ({"country": "fr"}, "country"),
        ({"baseline": None}, "baseline simulation"),
        ({"reform": None}, "reform simulation"),
        ({"region_code": None}, "region"),
        ({"dataset_name": None}, "dataset"),
        ({"year": None}, "year"),
    ],
)
def test_a_report_missing_a_row_it_calculates_on_is_not_rerun(missing, named) -> None:
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, **missing))

    with pytest.raises(EconomyRerunConflictError) as refused:
        _rerun_report(rerun_service(store))

    assert refused.value.code == "rerun_not_supported"
    assert named in refused.value.detail
    assert store.rerun_reads == []


def test_a_rerun_modal_refuses_fails_only_its_new_runs_and_names_them() -> None:
    store = FakeRerunStore()

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _rerun_report(
            rerun_service(store, caller=FakeCaller(failure=ConnectionError("no")))
        )

    error = unavailable.value
    assert (error.code, error.record_id, error.run_id) == (
        "modal_call_refused",
        REPORT_ID,
        UUID(int=1),
    )
    assert "the report's new run" in error.detail
    ((run_id, simulation_run_ids, message),) = store.failed_runs
    assert (run_id, simulation_run_ids) == (UUID(int=1), (UUID(int=2), UUID(int=3)))
    assert message.startswith("modal_call_refused: Modal did not accept the report")


def test_a_rerun_its_coordinator_claimed_meanwhile_is_answered_created() -> None:
    store = FakeRerunStore(claimed=True)

    rerun = _rerun_report(
        rerun_service(store, caller=FakeCaller(failure=TimeoutError("late")))
    )

    assert store.failed_runs == []
    assert rerun.report_run_id == UUID(int=1)


def test_a_stored_policy_the_current_catalog_cannot_set_is_located_on_its_side() -> (
    None
):
    store = FakeRerunStore(
        inputs_failure=ReportSideError(
            "reform", MissingPolicyParametersError(("gov.old.parameter",))
        )
    )

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _rerun_report(rerun_service(store))

    assert refused.value.code == "missing_parameters"
    ((reason,),) = (refused.value.reasons,)
    assert reason.loc == ("report", "reform", "policy_id", "gov.old.parameter")
    assert POLICYENGINE_VERSION in reason.msg
    assert store.report_reruns == []


def test_a_stored_dynamic_without_values_is_refused_naming_the_report_side() -> None:
    store = FakeRerunStore(
        inputs_failure=ReportSideError(
            "baseline", DynamicWithoutValuesError("store text: no values")
        )
    )
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store, caller=caller))

    assert (refused.value.code, refused.value.detail) == (
        "dynamic_without_values",
        "us's stored dynamic that the report's baseline names has no parameter "
        "values the service can read.",
    )
    assert (store.report_reruns, caller.report_runs) == ([], [])


def test_a_rerun_asking_for_cliffs_with_a_dynamic_without_values_starts_nothing() -> (
    None
):
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        inputs_failure=ReportSideError(
            "reform", DynamicWithoutValuesError("store text: no values")
        ),
    )
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(
            rerun_service(store, caller=caller), ReportRerunRequest(include_cliffs=True)
        )

    assert refused.value.code == "dynamic_without_values"
    assert (store.report_reruns, store.cliff_requests) == ([], [])
    assert (caller.report_runs, caller.cliff_calculations) == ([], [])


def test_a_stored_simulations_dynamic_without_values_is_refused() -> None:
    store = FakeRerunStore(
        inputs_failure=DynamicWithoutValuesError("store text: no values")
    )
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_simulation(rerun_service(store, caller=caller))

    assert (refused.value.code, refused.value.detail) == (
        "dynamic_without_values",
        "us's stored dynamic that the simulation names has no parameter values "
        "the service can read.",
    )
    assert (store.simulation_reruns, caller.simulation_runs) == ([], [])


def test_a_stored_windows_dynamic_without_values_is_refused_naming_the_side() -> None:
    store = FakeRerunStore(
        report_definition=STORED_WINDOW,
        inputs_failure=ReportSideError(
            "reform", DynamicWithoutValuesError("store text: no values")
        ),
    )
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store, caller=caller, advancer=FakeAdvancer(store)))

    assert (refused.value.code, refused.value.detail) == (
        "dynamic_without_values",
        "us's stored dynamic that the report's reform names has no parameter "
        "values the service can read.",
    )
    assert (store.windows, caller.report_runs) == ([], [])


def _started_cliff_runs(caller: FakeCaller) -> set[UUID]:
    """Return the simulation runs whose cliff calculations the service started."""
    return {
        SimulationExecutionInput.model_validate(payload).simulation_execution_id
        for _, payload, _, _ in caller.cliff_calculations
    }


def test_a_rerun_asking_for_cliffs_joins_the_run_and_starts_its_cliffs() -> None:
    """Answer 4b: a re-run on the current versions joins and adds its cliffs."""
    joined = FoundReportRun(
        id=UUID(int=90),
        inserted=False,
        status=ReportRunStatus.SUCCEEDED,
        baseline_simulation_run_id=UUID(int=91),
        reform_simulation_run_id=UUID(int=92),
    )
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        joined_report_run=joined,
    )
    caller = FakeCaller()

    rerun = _rerun_report(
        rerun_service(store, caller=caller), ReportRerunRequest(include_cliffs=True)
    )

    assert caller.report_runs == []
    assert _started_cliff_runs(caller) == {UUID(int=91), UUID(int=92)}
    (proposed,) = store.cliff_requests
    assert (rerun.report_run_id, rerun.status) == (
        UUID(int=90),
        ReportRunStatus.SUCCEEDED,
    )
    assert rerun.cliffs is not None
    assert rerun.cliffs.baseline.cliff_result_id == proposed[UUID(int=91)]
    assert rerun.cliffs.reform.cliff_result_id == proposed[UUID(int=92)]
    assert rerun.cliffs.reform.status is SimulationStatus.PENDING


def test_a_created_rerun_asking_for_cliffs_starts_its_runs_cliffs() -> None:
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, keyed=True))
    caller = FakeCaller()

    rerun = _rerun_report(
        rerun_service(store, caller=caller), ReportRerunRequest(include_cliffs=True)
    )

    assert len(caller.report_runs) == 1
    assert _started_cliff_runs(caller) == {
        rerun.baseline_simulation_run_id,
        rerun.reform_simulation_run_id,
    }
    report = ReportExecutionInput.model_validate(caller.report_runs[0][1])
    assert report.reform.options == {"spm": STORED_OPTIONS["spm"]}


def test_a_forced_rerun_whose_cliff_calculations_cannot_be_written_starts_nothing() -> (
    None
):
    """Review round 1: a 503 after a forced run's start would leave extra runs."""
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, keyed=True),
        cliff_failure=DATABASE_ERROR,
    )
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _rerun_report(
            rerun_service(store, caller=caller),
            ReportRerunRequest(force=True, include_cliffs=True),
        )

    assert unavailable.value.code == "database_unavailable"
    assert store.report_reruns == []
    assert (caller.report_runs, caller.cliff_calculations) == ([], [])


def test_a_rerun_whose_coordinator_modal_refuses_still_starts_its_cliffs() -> None:
    """Review round 2: written with the report run, so started before its call."""
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, keyed=True))
    caller = FakeCaller(failure=RuntimeError("refused"))

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _rerun_report(
            rerun_service(store, caller=caller),
            ReportRerunRequest(include_cliffs=True),
        )

    assert unavailable.value.code == "modal_call_refused"
    (created,) = store.report_reruns
    assert _started_cliff_runs(caller) == {
        created.baseline.simulation_run_id,
        created.reform.simulation_run_id,
    }


def test_a_rerun_not_asking_for_cliffs_touches_no_cliff_calculation() -> None:
    store = FakeRerunStore(report_definition=replace(STORED_REPORT, keyed=True))
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    assert (store.cliff_requests, caller.cliff_calculations) == ([], [])
    assert rerun.cliffs is None


def test_a_stored_report_asking_for_cliffs_is_rerun_with_its_cliffs() -> None:
    """Interim answer B is lifted: created before C1 · 27 with ``include_cliffs``.

    Its runs are forced (interim answer B), its stored option never reaches
    the coordinator, and it asks for each new run's cliffs (the user,
    2026-11-17).
    """
    store = FakeRerunStore(
        report_definition=replace(
            STORED_REPORT, inputs={**STORED_OPTIONS, "include_cliffs": True}
        )
    )
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    (created,) = store.report_reruns
    assert created.forced is True
    report = ReportExecutionInput.model_validate(caller.report_runs[0][1])
    assert report.baseline.options == {"spm": STORED_OPTIONS["spm"]}
    assert _started_cliff_runs(caller) == {
        created.baseline.simulation_run_id,
        created.reform.simulation_run_id,
    }
    assert rerun.cliffs is not None


def test_a_stored_report_whose_cliffs_were_not_asked_for_is_rerun() -> None:
    store = FakeRerunStore(
        report_definition=replace(
            STORED_REPORT, inputs={**STORED_OPTIONS, "include_cliffs": False}
        )
    )
    caller = FakeCaller()

    rerun = _rerun_report(rerun_service(store, caller=caller))

    assert len(store.report_reruns) == 1
    assert caller.cliff_calculations == []
    assert rerun.cliffs is None


def test_a_stored_windows_cliff_option_never_reaches_its_years() -> None:
    store = FakeRerunStore(
        report_definition=replace(
            STORED_WINDOW, inputs={**STORED_OPTIONS, "include_cliffs": True}
        )
    )
    caller = FakeCaller()
    advancer = FakeAdvancer(store)

    _rerun_report(rerun_service(store, caller=caller, advancer=advancer))

    assert len(caller.report_runs) == 3
    for _, payload, _, _ in caller.report_runs:
        report = ReportExecutionInput.model_validate(payload)
        assert report.reform.options == {"spm": STORED_OPTIONS["spm"]}
    assert (store.cliff_requests, caller.cliff_calculations) == ([], [])


@pytest.mark.parametrize(
    "stored",
    [STORED_WINDOW, replace(STORED_REPORT, kind="household")],
    ids=["budget-window", "household"],
)
def test_a_rerun_of_a_report_without_cliffs_asking_for_them_is_refused(
    stored,
) -> None:
    """Budget windows and household reports calculate no cliffs."""
    store = FakeRerunStore(report_definition=stored)
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _rerun_report(
            rerun_service(store, caller=caller),
            ReportRerunRequest(include_cliffs=True),
        )

    assert refused.value.code == "cliffs_not_available"
    ((reason,),) = (refused.value.reasons,)
    assert (reason.loc, reason.type) == (
        ("body", "include_cliffs"),
        "cliffs_not_available",
    )
    assert (store.rerun_reads, store.report_reruns, store.windows) == ([], [], [])
    assert (caller.report_runs, caller.cliff_calculations) == ([], [])


def test_a_stored_region_the_current_catalog_lacks_is_refused_naming_the_report() -> (
    None
):
    store = FakeRerunStore(inputs_failure=UnknownRegionError("the region is gone"))

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store))

    assert refused.value.code == "unknown_region"
    assert refused.value.detail == (
        f"us's catalog version for .py {POLICYENGINE_VERSION} has no region us, "
        "which the report names."
    )


def test_a_stored_dataset_the_bundle_lacks_is_refused() -> None:
    store = FakeRerunStore(
        catalog=replace(
            CATALOG, dataset=CatalogDataset(id=CATALOG.dataset.id, name="cps_2019")
        )
    )

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store))

    assert refused.value.code == "dataset_not_in_bundle"
    assert "cps_2019" in refused.value.detail
    assert store.report_reruns == []


def test_a_regions_default_the_bundle_lacks_is_refused_as_that_default() -> None:
    # A record stored on its region's default reads the version's default,
    # so the refusal names that dataset as the region's default, not as the
    # stored record's.
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, dataset_is_region_default=True),
        catalog=replace(
            CATALOG, dataset=CatalogDataset(id=CATALOG.dataset.id, name="cps_2019")
        ),
    )

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store))

    assert refused.value.code == "dataset_not_in_bundle"
    assert refused.value.detail == (
        f"The v2 worker for .py {POLICYENGINE_VERSION} has no dataset cps_2019, "
        "region us's default dataset on that version."
    )


def test_a_database_that_cannot_be_read_is_unavailable_before_any_call() -> None:
    store = FakeRerunStore(read_failure=DATABASE_ERROR)
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _rerun_report(rerun_service(store, caller=caller))

    assert unavailable.value.code == "database_unavailable"
    assert caller.report_runs == []


@pytest.mark.parametrize("record", ["report", "simulation"])
def test_a_run_that_keeps_failing_before_it_is_read_is_answered_unavailable(
    record: str,
) -> None:
    """Nothing was written, so the caller is told to ask again (503)."""
    store = FakeRerunStore(rerun_failure=SharedRowNotSettledError("kept failing"))
    caller = FakeCaller()
    rerun = _rerun_report if record == "report" else _rerun_simulation

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        rerun(rerun_service(store, caller=caller))

    assert unavailable.value.code == "database_unavailable"
    assert (caller.report_runs, caller.simulation_runs) == ([], [])


def test_a_rerun_whose_commit_is_unconfirmed_may_have_written_its_run() -> None:
    store = FakeRerunStore(
        rerun_failure=EconomyRecordOutcomeUnknownError("commit failed")
    )
    store.rerun_failure.__cause__ = DATABASE_ERROR

    with pytest.raises(EconomySubmissionOutcomeUnknownError) as unknown:
        _rerun_report(rerun_service(store))

    assert (unknown.value.record, unknown.value.rerun) == ("report", True)
    assert unknown.value.error_type == "OperationalError"


def test_a_report_on_its_regions_default_reads_the_versions_default() -> None:
    # .py 6.28.9 renamed the US datasets: a report stored on its region's
    # default names no dataset, so the requested version's default is read.
    store = FakeRerunStore(
        report_definition=replace(STORED_REPORT, dataset_is_region_default=True)
    )

    _rerun_report(rerun_service(store))

    ((request, _sides),) = store.rerun_reads
    assert (request.region_code, request.dataset_name) == ("us", None)


def test_a_window_on_its_regions_default_reads_the_versions_default() -> None:
    store = FakeRerunStore(
        report_definition=replace(STORED_WINDOW, dataset_is_region_default=True)
    )

    _rerun_report(rerun_service(store, advancer=FakeAdvancer(store)))

    ((request, _sides),) = store.rerun_reads
    assert (request.region_code, request.dataset_name) == ("us", None)


def test_a_simulation_on_its_regions_default_reads_the_versions_default() -> None:
    store = FakeRerunStore(
        simulation_definition=replace(STORED_SIMULATION, dataset_is_region_default=True)
    )

    _rerun_simulation(rerun_service(store))

    ((request, _choice),) = store.simulation_reads
    assert (request.region_code, request.dataset_name) == ("us", None)


def test_a_simulation_is_rerun_as_a_new_run_of_it() -> None:
    store = FakeRerunStore()
    caller = FakeCaller()

    rerun = _rerun_simulation(rerun_service(store, caller=caller))

    ((request, choice),) = store.simulation_reads
    assert (request.country, request.region_code, request.dataset_name) == (
        "us",
        "us",
        "populace_us_2024",
    )
    assert (request.policyengine_version, request.year) == (POLICYENGINE_VERSION, 2027)
    assert choice == STORED_SIMULATION.choice
    assert store.simulation_reruns == [
        NewSimulationRerun(
            simulation_id=SIMULATION_ID,
            run_id=UUID(int=1),
            population=CATALOG.population(2027),
            versions=VERSIONS,
        )
    ]
    ((_, payload, context, observed),) = caller.simulation_runs
    assert payload["simulation_execution_id"] == str(UUID(int=1))
    assert (payload["policy"], payload["year"]) == (REFORM, 2027)
    assert context["simulation_run_id"] == str(UUID(int=1))
    assert observed == OBSERVED
    assert store.recorded_calls == [(UUID(int=1), "fc-worker")]
    assert rerun.model_dump() == {
        "simulation_id": SIMULATION_ID,
        "simulation_run_id": UUID(int=1),
        "status": SimulationStatus.PENDING,
    }


@pytest.mark.parametrize(
    "status", [SimulationStatus.PENDING, SimulationStatus.SUCCEEDED]
)
def test_a_simulation_rerun_joining_a_run_answers_it_and_starts_no_call(
    status: SimulationStatus,
) -> None:
    """Answer 3: a run under way, or one that succeeded on these versions."""
    joined = FoundSimulationRun(id=UUID(int=99), inserted=False, status=status)
    store = FakeRerunStore(joined_simulation_run=joined)
    caller = FakeCaller()

    rerun = _rerun_simulation(rerun_service(store, caller=caller))

    assert caller.simulation_runs == []
    assert store.recorded_calls == []
    assert store.failed_runs == []
    assert rerun.model_dump() == {
        "simulation_id": SIMULATION_ID,
        "simulation_run_id": UUID(int=99),
        "status": status,
    }


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"kind": "household"}, "only through its report"),
        ({"kind": "unsupported"}, "this type of"),
        ({"country": None}, "country"),
        ({"country": "fr"}, "country"),
        ({"region_code": None}, "region"),
        ({"dataset_name": None}, "dataset"),
        ({"year": None}, "year"),
    ],
)
def test_a_simulation_the_service_cannot_rerun_is_refused(changes, named) -> None:
    store = FakeRerunStore(simulation_definition=replace(STORED_SIMULATION, **changes))

    with pytest.raises(EconomyRerunConflictError) as refused:
        _rerun_simulation(rerun_service(store))

    assert refused.value.code == "rerun_not_supported"
    assert named in refused.value.detail
    assert store.simulation_reads == []


def test_a_simulation_rerun_modal_refuses_is_failed_and_named() -> None:
    store = FakeRerunStore()

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _rerun_simulation(
            rerun_service(store, caller=FakeCaller(failure=ConnectionError("no")))
        )

    error = unavailable.value
    assert (error.code, error.record_id, error.run_id) == (
        "modal_call_refused",
        SIMULATION_ID,
        UUID(int=1),
    )
    assert store.failed_runs[0][0] == UUID(int=1)


def test_a_simulations_stored_policy_is_located_on_the_simulation() -> None:
    store = FakeRerunStore(
        inputs_failure=MissingPolicyParametersError(
            ("gov.old.elasticity",), source="dynamic"
        )
    )

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _rerun_simulation(rerun_service(store))

    ((reason,),) = (refused.value.reasons,)
    assert reason.loc == ("simulation", "dynamic_id", "gov.old.elasticity")


@pytest.mark.parametrize("record", ["report", "simulation"])
def test_a_record_deleted_after_its_reads_is_not_found(record) -> None:
    service = rerun_service(FakeRerunStore(rerun_failure=RerunRecordDeletedError()))
    rerun = _rerun_report if record == "report" else _rerun_simulation

    with pytest.raises(EconomyRecordNotFoundError) as missing:
        rerun(service)

    assert missing.value.record == record


@pytest.mark.parametrize(
    ("deleted", "code", "detail"),
    [
        (
            EconomyRecordReferenceError("simulation_runs", "dataset_id"),
            "unknown_dataset",
            "a dataset the report names no longer exists",
        ),
        (
            EconomyRecordReferenceError("simulation_runs", "simulation_id"),
            "missing_reference",
            "a simulation the report names no longer exists",
        ),
    ],
)
def test_a_row_deleted_after_a_reruns_reads_is_refused_naming_the_report(
    deleted, code, detail
) -> None:
    store = FakeRerunStore(rerun_failure=deleted)

    with pytest.raises(EconomySubmissionRefusedError) as refused:
        _rerun_report(rerun_service(store))

    assert (refused.value.code, refused.value.detail) == (code, detail)


def test_a_budget_window_is_rerun_as_a_new_window_run_and_its_first_years_started():
    """Interim answer B: a window has no keys yet, so every year is recalculated."""
    store = FakeRerunStore(report_definition=STORED_WINDOW)
    caller = FakeCaller()
    advancer = FakeAdvancer(store)

    rerun = _rerun_report(rerun_service(store, caller=caller, advancer=advancer))

    ((request, (baseline, reform)),) = store.rerun_reads
    assert (request.policyengine_version, request.year) == (POLICYENGINE_VERSION, 2026)
    assert (request.region_code, request.dataset_name) == ("us", "populace_us_2024")
    assert (baseline, reform) == (
        STORED_WINDOW.baseline.choice,
        STORED_WINDOW.reform.choice,
    )
    (window,) = store.windows
    assert (window.report_id, window.window_run_id, window.recalculate) == (
        REPORT_ID,
        UUID(int=1),
        True,
    )
    assert (window.population, window.versions) == (CATALOG.population(2026), VERSIONS)
    assert [window_year.year for window_year in window.years] == [2026, 2027, 2028]
    for window_year in window.years:
        baseline_id, reform_id = WINDOW_SIMULATION_IDS[window_year.year]
        assert window_year.baseline.simulation_id == baseline_id
        assert window_year.reform.simulation_id == reform_id
    assert advancer.advances == [window.window_run_id]
    assert len(caller.report_runs) == 3
    for (year_to_start, _), (_, payload, context, observed) in zip(
        advancer.started, caller.report_runs, strict=True
    ):
        report = ReportExecutionInput.model_validate(payload)
        assert report.baseline.year == report.reform.year == year_to_start.year
        assert report.reform.policy == REFORM
        assert report.reform.options == {"spm": STORED_OPTIONS["spm"]}
        assert RunCallContext.model_validate(context).report_run == (
            year_to_start.run_ids
        )
        assert observed == OBSERVED
    assert rerun.model_dump() == {
        "report_id": REPORT_ID,
        "report_run_id": window.years[0].report_run_id,
        "budget_window_run_id": window.window_run_id,
        "status": ReportRunStatus.PENDING,
        "years": [
            {
                "year": window_year.year,
                "report_run_id": window_year.report_run_id,
                "baseline_simulation_id": window_year.baseline.simulation_id,
                "baseline_simulation_run_id": window_year.baseline.simulation_run_id,
                "baseline_reused": False,
                "reform_simulation_id": window_year.reform.simulation_id,
                "reform_simulation_run_id": window_year.reform.simulation_run_id,
                "reform_reused": False,
            }
            for window_year in window.years
        ],
    }


def test_every_year_of_a_window_rerun_is_started_as_a_budget_window_year() -> None:
    store = FakeRerunStore(report_definition=STORED_WINDOW)
    caller = FakeCaller()

    _rerun_report(rerun_service(store, caller=caller, advancer=FakeAdvancer(store)))

    assert [
        payload.get("report_type") for (_, payload, _, _) in caller.report_runs
    ] == ["budget_window_year"] * 3


def test_a_forced_window_rerun_recalculates_every_year() -> None:
    store = FakeRerunStore(report_definition=STORED_WINDOW)

    rerun = _rerun_report(
        rerun_service(store, advancer=FakeAdvancer(store)),
        ReportRerunRequest(force=True),
    )

    (window,) = store.windows
    assert window.recalculate is True
    assert not any(year.baseline_reused for year in rerun.years)


KEYED_WINDOW = replace(STORED_WINDOW, keyed=True)


def test_a_keyed_windows_rerun_joins_its_window_run_and_starts_no_year() -> None:
    """Answers 3 and 8: the window run on these versions is answered as it is."""
    joined = FoundBudgetWindow(
        report_id=REPORT_ID,
        report_inserted=False,
        window_run=FoundWindowRun(
            id=UUID(int=81), inserted=False, status=ReportRunStatus.SUCCEEDED
        ),
        years=tuple(
            FoundWindowYear(
                year=year,
                report_run_id=UUID(int=82 + offset),
                baseline=FoundSide(
                    simulation_id=WINDOW_SIMULATION_IDS[year][0],
                    simulation_run_id=UUID(int=90 + offset),
                    run_inserted=False,
                ),
                reform=FoundSide(
                    simulation_id=WINDOW_SIMULATION_IDS[year][1],
                    simulation_run_id=UUID(int=95 + offset),
                    run_inserted=False,
                ),
            )
            for offset, year in enumerate((2026, 2027, 2028))
        ),
    )
    store = FakeRerunStore(report_definition=KEYED_WINDOW, joined_window=joined)
    caller = FakeCaller()
    advancer = FakeAdvancer(store)

    rerun = _rerun_report(rerun_service(store, caller=caller, advancer=advancer))

    (window,) = store.windows
    assert window.recalculate is False
    assert (advancer.advances, caller.report_runs) == ([], [])
    assert (rerun.budget_window_run_id, rerun.status, rerun.report_run_id) == (
        UUID(int=81),
        ReportRunStatus.SUCCEEDED,
        UUID(int=82),
    )
    assert all(year.baseline_reused for year in rerun.years)


def test_a_keyed_windows_rerun_with_no_run_on_its_versions_starts_a_new_one() -> None:
    store = FakeRerunStore(report_definition=KEYED_WINDOW)
    advancer = FakeAdvancer(store)

    rerun = _rerun_report(rerun_service(store, advancer=advancer))

    (window,) = store.windows
    assert window.recalculate is False
    assert advancer.advances == [window.window_run_id]
    assert rerun.budget_window_run_id == window.window_run_id


def test_a_keyed_windows_forced_rerun_recalculates_every_year() -> None:
    store = FakeRerunStore(
        report_definition=KEYED_WINDOW,
        joined_window=FoundBudgetWindow(
            report_id=REPORT_ID,
            report_inserted=False,
            window_run=FoundWindowRun(
                id=UUID(int=81), inserted=False, status=ReportRunStatus.SUCCEEDED
            ),
            years=(),
        ),
    )
    advancer = FakeAdvancer(store)

    rerun = _rerun_report(
        rerun_service(store, advancer=advancer), ReportRerunRequest(force=True)
    )

    (window,) = store.windows
    assert window.recalculate is True
    assert advancer.advances == [window.window_run_id]
    assert rerun.budget_window_run_id == window.window_run_id


def test_a_window_rerun_whose_first_year_modal_refuses_names_the_window_run() -> None:
    store = FakeRerunStore(report_definition=STORED_WINDOW)
    caller = FakeCaller(failure=RuntimeError("Modal is unavailable"))

    with pytest.raises(EconomySubmissionUnavailableError) as refused:
        _rerun_report(rerun_service(store, caller=caller, advancer=FakeAdvancer(store)))

    error = refused.value
    (window,) = store.windows
    assert (error.code, error.record_id, error.run_id) == (
        "modal_call_refused",
        REPORT_ID,
        window.window_run_id,
    )
    assert "the report's new run" in error.detail


@pytest.mark.parametrize(
    "changes",
    [
        {"window_years": ()},
        {"budget_window_size": 4},
        # A year missing from the newest window run, as one naming no reform is.
        {"window_years": STORED_WINDOW.window_years[::2]},
        {
            "window_years": (
                STORED_WINDOW.window_years[0],
                STORED_WINDOW.window_years[2],
                STORED_WINDOW.window_years[1],
            )
        },
    ],
)
def test_a_window_whose_years_cannot_be_rerun_is_refused(changes) -> None:
    store = FakeRerunStore(report_definition=replace(STORED_WINDOW, **changes))

    with pytest.raises(EconomyRerunConflictError) as refused:
        _rerun_report(rerun_service(store, advancer=FakeAdvancer(store)))

    assert refused.value.code == "rerun_not_supported"
    assert "complete budget-window calculation" in refused.value.detail
    assert (store.rerun_reads, store.windows) == ([], [])
