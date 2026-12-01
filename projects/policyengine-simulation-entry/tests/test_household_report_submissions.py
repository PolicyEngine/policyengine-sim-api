"""The household report service: what it reads, creates and starts, and refuses.

The store, the manifest and the Modal call are faked
(``household_report_fakes``); the store's own SQL is tested in the
persistence library.
"""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

import pytest
from household_report_fakes import (
    CATALOG_VERSION_ID,
    CTC_AMOUNT,
    DYNAMIC_ID,
    DYNAMIC_VALUES,
    ELASTICITY,
    HOUSEHOLD_ID,
    MODEL_ID,
    POLICY_ID,
    REFORM,
    SITUATION,
    STORED_DOCUMENT,
    FakeHouseholdReportCaller,
    FakeHouseholdReportStore,
    FakeHouseholdWorkers,
    household_report_request,
    household_report_service,
    manifest_household_worker,
)
from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionRequest,
)
from policyengine_simulation_contract.household_report_execution import (
    HouseholdReportRunCalculation,
)
from policyengine_simulation_entry import household_report_calculations
from policyengine_simulation_entry.economy_submission_errors import (
    EconomySubmissionOutcomeUnknownError,
    EconomySubmissionRefusedError,
    EconomySubmissionUnavailableError,
    EconomySubmissionUnprocessableError,
)
from policyengine_simulation_entry.household_report_api_models import (
    HouseholdReportCreated,
)
from policyengine_simulation_entry.household_report_submissions import (
    HouseholdReportBuildError,
    HouseholdReportSideInputs,
    household_report_calculation,
)
from policyengine_simulation_entry.household_workers import (
    HouseholdFunctionUnavailableError,
    VersionManifestUnavailableError,
)
from policyengine_simulation_persistence import (
    DynamicWithoutValuesError,
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    FoundReportRun,
    HouseholdReportDefinition,
    MissingPolicyParametersError,
    OverlappingReformError,
    ProposedSide,
    ReportRunStatus,
    ReportSideError,
    RunVersions,
    SimulationChoice,
    SimulationReform,
    StoredHousehold,
    UnknownCatalogVersionError,
    UnknownDynamicError,
    UnknownHouseholdError,
    UnknownPolicyError,
)
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

# The service's IDs, in the order it takes them: the report, its run, then
# each side's simulation and simulation run.
REPORT_ID, RUN_ID, BASELINE_ID, BASELINE_RUN_ID, REFORM_ID, REFORM_RUN_ID = (
    UUID(int=number) for number in range(1, 7)
)
CONTEXT = {"observability_id": "6e1f3d4c-0a5b-4c39-9d2e-7f8a9b0c1d2e"}
DATABASE_ERROR = OperationalError("SELECT 1", {}, Exception("server closed"))


def _submit(service, request=None):
    return asyncio.run(
        service.submit_report(
            request or household_report_request(), observability_context=CONTEXT
        )
    )


def _side_request(calculation_id: UUID, parameters: dict) -> dict:
    worker = manifest_household_worker("us")
    return {
        "schema_version": 1,
        "calculation_id": str(calculation_id),
        "country": "us",
        "year": "2026",
        "household": SITUATION,
        "policy": {"parameters": parameters},
        "add_missing_variables": True,
        "spm_selection_source": "request",
        "bundle": worker.bundle.model_dump(mode="json"),
    }


def test_a_household_report_is_created_and_its_household_function_started():
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()
    service = household_report_service(store, caller=caller)

    created = _submit(service)

    assert created == HouseholdReportCreated(
        report_id=REPORT_ID,
        report_run_id=RUN_ID,
        status=ReportRunStatus.PENDING,
        year=2026,
        baseline_simulation_id=BASELINE_ID,
        baseline_simulation_run_id=BASELINE_RUN_ID,
        reform_simulation_id=REFORM_ID,
        reform_simulation_run_id=REFORM_RUN_ID,
    )
    worker = manifest_household_worker("us")
    assert store.reads == [
        {
            "country": "us",
            "household_id": HOUSEHOLD_ID,
            "choices": {
                "baseline": SimulationChoice(policy_id=None, dynamic_id=None),
                "reform": SimulationChoice(policy_id=POLICY_ID, dynamic_id=None),
            },
            "policyengine_version": worker.bundle.policyengine_version,
        }
    ]
    # Answer 8: the report and its simulations are found or created by key.
    (report,) = store.keyed_reports
    assert report.definition == HouseholdReportDefinition(
        country="us",
        baseline=SimulationChoice(policy_id=None, dynamic_id=None),
        reform=SimulationChoice(policy_id=POLICY_ID, dynamic_id=None),
        household_id=HOUSEHOLD_ID,
        year=2026,
    )
    assert (report.report_id, report.run_id) == (REPORT_ID, RUN_ID)
    assert (report.tax_benefit_model_id, report.tax_benefit_model_version_id) == (
        MODEL_ID,
        CATALOG_VERSION_ID,
    )
    assert report.versions == RunVersions(
        country_package_version=worker.bundle.country_package_version,
        policyengine_version=worker.bundle.policyengine_version,
    )
    assert report.baseline == ProposedSide(
        simulation_id=BASELINE_ID, simulation_run_id=BASELINE_RUN_ID
    )
    assert report.reform == ProposedSide(
        simulation_id=REFORM_ID, simulation_run_id=REFORM_RUN_ID
    )
    ((called_worker, payload, report_run_id, context),) = caller.calls
    assert called_worker == worker
    assert (report_run_id, context) == (RUN_ID, CONTEXT)
    assert payload == {
        "schema_version": 1,
        "baseline": _side_request(BASELINE_RUN_ID, {}),
        "reform": _side_request(REFORM_RUN_ID, REFORM),
    }
    HouseholdReportRunCalculation.model_validate(payload)
    assert store.recorded_calls == [(RUN_ID, "fc-household-report")]


def test_a_report_of_the_baseline_alone_creates_and_calculates_one_side():
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()
    service = household_report_service(store, caller=caller)

    created = _submit(
        service,
        household_report_request(baseline={"policy_id": str(POLICY_ID)}, reform=None),
    )

    assert (created.reform_simulation_id, created.reform_simulation_run_id) == (
        None,
        None,
    )
    assert store.reads[0]["choices"] == {
        "baseline": SimulationChoice(policy_id=POLICY_ID, dynamic_id=None)
    }
    (report,) = store.keyed_reports
    assert (report.reform, report.definition.reform) == (None, None)
    assert report.definition.baseline.policy_id == POLICY_ID
    ((_, payload, _, _),) = caller.calls
    assert payload["reform"] is None
    assert payload["baseline"]["policy"] == {"parameters": REFORM}


def test_each_sides_dynamic_is_read_keyed_and_applied_with_its_policy():
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()
    # One dynamic on both sides, as a report names it (C1 · 35, Q5).
    request = household_report_request(
        baseline={"dynamic_id": str(DYNAMIC_ID)},
        reform={"policy_id": str(POLICY_ID), "dynamic_id": str(DYNAMIC_ID)},
    )

    _submit(household_report_service(store, caller=caller), request)

    baseline = SimulationChoice(policy_id=None, dynamic_id=DYNAMIC_ID)
    reform = SimulationChoice(policy_id=POLICY_ID, dynamic_id=DYNAMIC_ID)
    assert store.reads[0]["choices"] == {"baseline": baseline, "reform": reform}
    (report,) = store.keyed_reports
    assert (report.definition.baseline, report.definition.reform) == (
        baseline,
        reform,
    )
    ((_, payload, _, _),) = caller.calls
    assert payload["baseline"] == _side_request(BASELINE_RUN_ID, DYNAMIC_VALUES)
    assert payload["reform"] == _side_request(
        REFORM_RUN_ID, {**REFORM, **DYNAMIC_VALUES}
    )


def test_household_report_keys_ignore_request_uuid_case():
    store = FakeHouseholdReportStore()
    service = household_report_service(store)
    for transform in (str.lower, str.upper):
        _submit(
            service,
            household_report_request(
                household_id=transform(str(HOUSEHOLD_ID)),
                reform={
                    "policy_id": transform(str(POLICY_ID)),
                    "dynamic_id": transform(str(DYNAMIC_ID)),
                },
            ),
        )

    lower, upper = (report.definition for report in store.keyed_reports)
    assert (lower.definition_key, lower.dataset_independent_key) == (
        upper.definition_key,
        upper.dataset_independent_key,
    )
    for side in ("baseline", "reform"):
        assert (
            lower.simulation(side).definition_key
            == upper.simulation(side).definition_key
        )


def test_a_report_with_a_dynamic_keys_apart_from_one_without():
    store = FakeHouseholdReportStore()
    service = household_report_service(store)
    _submit(service)
    _submit(
        household_report_service(store),
        household_report_request(
            baseline={"dynamic_id": str(DYNAMIC_ID)},
            reform={"policy_id": str(POLICY_ID), "dynamic_id": str(DYNAMIC_ID)},
        ),
    )

    static, dynamic = (report.definition for report in store.keyed_reports)
    assert static.definition_key != dynamic.definition_key
    assert (
        static.simulation("reform").definition_key
        != dynamic.simulation("reform").definition_key
    )


def test_a_saved_spm_selection_is_applied_to_both_sides():
    saved = {"scenario": "ce_trend", "geography_kind": "national"}
    store = FakeHouseholdReportStore(document={**STORED_DOCUMENT, "spm": saved})
    caller = FakeHouseholdReportCaller()

    _submit(household_report_service(store, caller=caller))

    ((_, payload, _, _),) = caller.calls
    for side in ("baseline", "reform"):
        assert payload[side]["spm"] == saved
        assert payload[side]["spm_selection_source"] == "saved_household"


@pytest.mark.parametrize(
    ("failure", "expected_type", "code"),
    [
        (
            HouseholdFunctionUnavailableError("no household function"),
            EconomySubmissionRefusedError,
            "no_household_function",
        ),
        (
            VersionManifestUnavailableError("unreadable"),
            EconomySubmissionUnavailableError,
            "manifest_unavailable",
        ),
    ],
)
def test_the_default_workers_household_function_is_needed(failure, expected_type, code):
    store = FakeHouseholdReportStore()
    service = household_report_service(
        store, workers=FakeHouseholdWorkers(failure=failure)
    )

    with pytest.raises(expected_type) as raised:
        _submit(service)

    assert raised.value.code == code
    assert (store.reads, store.keyed_reports) == ([], [])


def test_an_identical_request_joins_its_run_and_starts_no_call():
    """Answer 8: it ends on the report and run the first request created."""
    joined = FoundReportRun(
        id=UUID(int=90),
        inserted=False,
        status=ReportRunStatus.SUCCEEDED,
        baseline_simulation_run_id=UUID(int=91),
        reform_simulation_run_id=UUID(int=92),
    )
    store = FakeHouseholdReportStore(joined_run=joined)
    caller = FakeHouseholdReportCaller()

    created = _submit(household_report_service(store, caller=caller))

    assert created == HouseholdReportCreated(
        report_id=REPORT_ID,
        report_run_id=UUID(int=90),
        status=ReportRunStatus.SUCCEEDED,
        year=2026,
        baseline_simulation_id=BASELINE_ID,
        baseline_simulation_run_id=UUID(int=91),
        reform_simulation_id=REFORM_ID,
        reform_simulation_run_id=UUID(int=92),
    )
    assert (caller.calls, store.recorded_calls, store.failed_runs) == ([], [], [])


def test_a_created_run_is_calculated_on_the_side_runs_it_names():
    """A side's run another report run created is the side's calculation ID."""
    shared_baseline_run = UUID(int=77)
    store = FakeHouseholdReportStore(joined_side_runs={"baseline": shared_baseline_run})
    caller = FakeHouseholdReportCaller()

    created = _submit(household_report_service(store, caller=caller))

    ((_, payload, report_run_id, _),) = caller.calls
    assert report_run_id == RUN_ID
    assert payload["baseline"]["calculation_id"] == str(shared_baseline_run)
    assert payload["reform"]["calculation_id"] == str(REFORM_RUN_ID)
    assert created.baseline_simulation_run_id == shared_baseline_run


def test_a_policy_compared_with_itself_is_calculated_on_one_run():
    """Its two sides are one simulation, so the store names one run twice."""
    store = FakeHouseholdReportStore(joined_side_runs={"reform": BASELINE_RUN_ID})
    caller = FakeHouseholdReportCaller()

    _submit(
        household_report_service(store, caller=caller),
        household_report_request(reform={"policy_id": None}),
    )

    ((_, payload, _, _),) = caller.calls
    assert payload["baseline"] == payload["reform"]
    HouseholdReportRunCalculation.model_validate(payload)


@pytest.mark.parametrize(
    ("failure", "expected_type", "code", "detail"),
    [
        (
            UnknownCatalogVersionError("no catalog version"),
            EconomySubmissionRefusedError,
            "unknown_catalog_version",
            "us has no catalog version for .py 6.17.1, the default v2 worker's "
            "version.",
        ),
        (
            UnknownHouseholdError("us has no household"),
            EconomySubmissionRefusedError,
            "unknown_household",
            "us has no stored household the request names.",
        ),
        (
            ReportSideError("reform", UnknownPolicyError("no policy")),
            EconomySubmissionRefusedError,
            "unknown_policy",
            "us has no stored policy the request's reform names.",
        ),
        # A dynamic of another country is refused as a missing one.
        (
            ReportSideError("baseline", UnknownDynamicError("no dynamic")),
            EconomySubmissionRefusedError,
            "unknown_dynamic",
            "us has no stored dynamic the request's baseline names.",
        ),
        (
            ReportSideError("reform", DynamicWithoutValuesError("no values")),
            EconomySubmissionRefusedError,
            "dynamic_without_values",
            "us's stored dynamic that the request's reform names has no parameter "
            "values the service can read.",
        ),
        (
            DATABASE_ERROR,
            EconomySubmissionUnavailableError,
            "database_unavailable",
            "The simulation database could not be read.",
        ),
    ],
    ids=[
        "catalog-version",
        "household",
        "policy",
        "dynamic",
        "dynamic-without-values",
        "database",
    ],
)
def test_each_missing_input_is_refused_before_anything_is_written(
    failure, expected_type, code, detail
):
    store = FakeHouseholdReportStore(read_failure=failure)
    caller = FakeHouseholdReportCaller()

    with pytest.raises(expected_type) as raised:
        _submit(household_report_service(store, caller=caller))

    assert (raised.value.code, raised.value.detail) == (code, detail)
    assert (store.keyed_reports, caller.calls) == ([], [])


def test_a_policy_setting_missing_parameters_is_refused_on_its_side():
    store = FakeHouseholdReportStore(
        read_failure=ReportSideError(
            "baseline", MissingPolicyParametersError(["gov.a", "gov.b"])
        )
    )

    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        _submit(household_report_service(store))

    assert raised.value.code == "missing_parameters"
    assert [reason.loc for reason in raised.value.reasons] == [
        ("body", "baseline", "policy_id", "gov.a"),
        ("body", "baseline", "policy_id", "gov.b"),
    ]
    assert {reason.type for reason in raised.value.reasons} == {"missing_parameter"}
    assert store.keyed_reports == []


@pytest.mark.parametrize(
    ("error", "code", "reason_type"),
    [
        (
            MissingPolicyParametersError(["gov.simulation.a"], source="dynamic"),
            "missing_parameters",
            "missing_parameter",
        ),
        (
            OverlappingReformError(["gov.simulation.a"]),
            "overlapping_parameters",
            "overlapping_parameter",
        ),
    ],
    ids=["missing-parameter", "overlapping-parameter"],
)
def test_a_dynamic_that_cannot_be_applied_is_refused_on_its_side(
    error, code, reason_type
):
    store = FakeHouseholdReportStore(read_failure=ReportSideError("reform", error))

    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        _submit(household_report_service(store))

    assert raised.value.code == code
    ((reason),) = raised.value.reasons
    assert (reason.loc, reason.type) == (
        ("body", "reform", "dynamic_id", "gov.simulation.a"),
        reason_type,
    )
    assert store.keyed_reports == []


@pytest.mark.parametrize(
    ("store", "reason_type"),
    [
        (FakeHouseholdReportStore(default_year=None), "household_without_default_year"),
        (
            FakeHouseholdReportStore(document={"people": "not a list of people"}),
            "household_unreadable",
        ),
    ],
    ids=["no-default-year", "unreadable"],
)
def test_a_household_that_cannot_be_calculated_is_refused(store, reason_type):
    caller = FakeHouseholdReportCaller()

    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        _submit(household_report_service(store, caller=caller))

    assert raised.value.code == "household_not_calculable"
    ((reason),) = raised.value.reasons
    assert (reason.loc, reason.type) == (("body", "household_id"), reason_type)
    # The detail is the service's own words, never the document's contents.
    assert "not a list of people" not in reason.msg
    assert (store.keyed_reports, caller.calls) == ([], [])


def test_a_household_the_contract_refuses_is_located_on_the_household():
    # A group no person belongs to has no members, which the contract refuses.
    document = {
        **STORED_DOCUMENT,
        "family": [*STORED_DOCUMENT["family"], {"id": "an empty family", "values": {}}],
    }
    store = FakeHouseholdReportStore(document=document)

    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        _submit(household_report_service(store))

    assert raised.value.code == "household_not_calculable"
    assert raised.value.reasons
    assert all(
        reason.loc[:3] == ("body", "household_id", "household")
        for reason in raised.value.reasons
    )
    assert store.keyed_reports == []


@pytest.mark.parametrize(
    ("column", "code"),
    [
        ("household_id", "unknown_household"),
        ("policy_id", "unknown_policy"),
        ("dynamic_id", "unknown_dynamic"),
        ("tax_benefit_model_version_id", "unknown_catalog_version"),
        (None, "missing_reference"),
    ],
)
def test_a_row_deleted_after_the_reads_is_refused_on_create(column, code):
    store = FakeHouseholdReportStore(
        create_failure=EconomyRecordReferenceError("simulations", column)
    )
    caller = FakeHouseholdReportCaller()

    with pytest.raises(EconomySubmissionRefusedError) as raised:
        _submit(household_report_service(store, caller=caller))

    assert raised.value.code == code
    assert caller.calls == []


def test_a_create_whose_commit_failed_may_exist():
    store = FakeHouseholdReportStore(
        create_failure=EconomyRecordOutcomeUnknownError("commit failed")
    )
    caller = FakeHouseholdReportCaller()

    with pytest.raises(EconomySubmissionOutcomeUnknownError) as raised:
        _submit(household_report_service(store, caller=caller))

    assert raised.value.record == "report"
    assert caller.calls == []


def test_a_create_the_database_cannot_take_is_unavailable():
    store = FakeHouseholdReportStore(create_failure=DATABASE_ERROR)

    with pytest.raises(EconomySubmissionUnavailableError) as raised:
        _submit(household_report_service(store))

    assert raised.value.code == "database_unavailable"
    assert raised.value.record_id is None


@pytest.mark.parametrize(
    ("caller", "error_type"),
    [
        (FakeHouseholdReportCaller(failure=RuntimeError("refused")), "RuntimeError"),
        (FakeHouseholdReportCaller(hang=True), "TimeoutError"),
    ],
    ids=["refused", "not-confirmed-in-time"],
)
def test_a_call_modal_does_not_confirm_fails_only_the_report_run(caller, error_type):
    """Its simulation runs may be another report run's (answer 8)."""
    store = FakeHouseholdReportStore()

    with pytest.raises(EconomySubmissionUnavailableError) as raised:
        _submit(household_report_service(store, caller=caller))

    assert raised.value.code == "modal_call_refused"
    assert raised.value.record_id == REPORT_ID
    assert store.failed_runs == [
        (
            RUN_ID,
            (),
            "modal_call_refused: Modal did not accept the report's call "
            f"({error_type}).",
        )
    ]
    assert store.recorded_calls == []


def test_a_call_modal_accepted_late_is_answered_pending():
    # The household function claimed the run, so the failure write changes nothing.
    store = FakeHouseholdReportStore(claimed=True)
    caller = FakeHouseholdReportCaller(failure=RuntimeError("late"))

    created = _submit(household_report_service(store, caller=caller))

    assert created.status is ReportRunStatus.PENDING
    assert store.failed_runs == []


def test_a_failure_write_that_fails_answers_pending():
    store = FakeHouseholdReportStore(fail_failure=DATABASE_ERROR)
    caller = FakeHouseholdReportCaller(failure=RuntimeError("refused"))

    created = _submit(household_report_service(store, caller=caller))

    assert created.status is ReportRunStatus.PENDING


@pytest.mark.parametrize(
    ("store", "status"),
    [
        (FakeHouseholdReportStore(record_failure=DATABASE_ERROR), "pending"),
        (FakeHouseholdReportStore(claimed=True), "running"),
    ],
    ids=["record-fails", "claimed-first"],
)
def test_the_answer_is_the_report_runs_status_once_its_call_is_recorded(store, status):
    created = _submit(household_report_service(store))

    assert created.status.value == status


def _stored_household(document: dict | None = None) -> StoredHousehold:
    return StoredHousehold(
        id=HOUSEHOLD_ID,
        country="us",
        default_year=2026,
        document=STORED_DOCUMENT if document is None else document,
    )


def test_a_report_runs_calculation_is_built_from_its_stored_inputs_alone():
    # A restart rebuilds the call from the stored report: its own year, not
    # the household's default year now.
    calculation = household_report_calculation(
        household=_stored_household(),
        year=2027,
        baseline=HouseholdReportSideInputs(
            simulation_run_id=BASELINE_RUN_ID,
            reform=SimulationReform(values={}, dynamic_parameters=frozenset()),
        ),
        reform=HouseholdReportSideInputs(
            simulation_run_id=REFORM_RUN_ID,
            reform=SimulationReform(values=REFORM, dynamic_parameters=frozenset()),
        ),
        worker=manifest_household_worker("us"),
    )

    payload = calculation.model_dump(mode="json")
    for side, run_id, parameters in (
        ("baseline", BASELINE_RUN_ID, {}),
        ("reform", REFORM_RUN_ID, REFORM),
    ):
        # Every side adds the household's missing variables.
        expected = {**_side_request(run_id, parameters), "year": "2027"}
        assert payload[side] == expected


def test_a_value_the_contract_refuses_is_located_on_the_field_that_sets_it():
    # The contract takes a parameter's value as a number, string, boolean or
    # list of them; an object is refused.
    refused_value = {"2026-01-01.2200-12-31": {"not": "a value"}}

    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        household_report_calculation(
            household=_stored_household(),
            year=2026,
            baseline=HouseholdReportSideInputs(
                simulation_run_id=BASELINE_RUN_ID,
                reform=SimulationReform(values={}, dynamic_parameters=frozenset()),
            ),
            reform=HouseholdReportSideInputs(
                simulation_run_id=REFORM_RUN_ID,
                reform=SimulationReform(
                    values={CTC_AMOUNT: refused_value, ELASTICITY: refused_value},
                    dynamic_parameters=frozenset({ELASTICITY}),
                ),
            ),
            worker=manifest_household_worker("us"),
        )

    assert raised.value.code == "household_not_calculable"
    fields = {reason.loc[:6] for reason in raised.value.reasons}
    assert fields == {
        ("body", "reform", "policy_id", "policy", "parameters", CTC_AMOUNT),
        ("body", "reform", "dynamic_id", "policy", "parameters", ELASTICITY),
    }


def test_a_calculation_of_the_baseline_alone_has_no_reform():
    calculation = household_report_calculation(
        household=_stored_household(),
        year=2026,
        baseline=HouseholdReportSideInputs(
            simulation_run_id=BASELINE_RUN_ID,
            reform=SimulationReform(values=REFORM, dynamic_parameters=frozenset()),
        ),
        worker=manifest_household_worker("us"),
    )

    assert calculation.reform is None
    assert calculation.baseline.calculation_id == BASELINE_RUN_ID
    assert calculation.baseline.policy.parameters == REFORM


def test_a_stored_household_the_builder_cannot_read_is_not_calculable():
    with pytest.raises(EconomySubmissionUnprocessableError) as raised:
        household_report_calculation(
            household=_stored_household({"people": "not a list of people"}),
            year=2026,
            baseline=HouseholdReportSideInputs(
                simulation_run_id=BASELINE_RUN_ID,
                reform=SimulationReform(values={}, dynamic_parameters=frozenset()),
            ),
            worker=manifest_household_worker("us"),
        )

    assert raised.value.code == "household_not_calculable"
    assert [reason.type for reason in raised.value.reasons] == ["household_unreadable"]


def test_one_simulation_run_on_both_sides_with_two_policies_is_built_wrong():
    # One run on both sides is one calculation, which a report comparing a
    # policy with itself names; with two policies it can't be one.
    with pytest.raises(
        HouseholdReportBuildError, match="one simulation run on both sides"
    ):
        household_report_calculation(
            household=_stored_household(),
            year=2026,
            baseline=HouseholdReportSideInputs(
                simulation_run_id=BASELINE_RUN_ID,
                reform=SimulationReform(values={}, dynamic_parameters=frozenset()),
            ),
            reform=HouseholdReportSideInputs(
                simulation_run_id=BASELINE_RUN_ID,
                reform=SimulationReform(values=REFORM, dynamic_parameters=frozenset()),
            ),
            worker=manifest_household_worker("us"),
        )


def test_a_refusal_of_the_missing_variables_option_is_the_services_fault():
    # A household report sets the option itself, so a refusal of it names no
    # field the caller sent.
    refused_request = {
        **_side_request(BASELINE_RUN_ID, {}),
        "add_missing_variables": [1],
    }
    with pytest.raises(ValidationError) as refused:
        HouseholdExecutionRequest.model_validate(refused_request)

    with pytest.raises(HouseholdReportBuildError, match="add_missing_variables"):
        household_report_calculations._contract_reasons(
            refused.value, "baseline", frozenset()
        )


def test_an_unconfirmed_call_is_logged_naming_its_report(caplog):
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller(failure=RuntimeError("refused"))

    with (
        caplog.at_level(logging.INFO),
        pytest.raises(EconomySubmissionUnavailableError),
    ):
        _submit(household_report_service(store, caller=caller))

    (record,) = [
        item
        for item in caplog.records
        if item.getMessage() == "household_report_call_unconfirmed"
    ]
    assert record.policyengine_attributes == {
        "error_type": "RuntimeError",
        "database_table": "reports",
        "database_row_id": str(REPORT_ID),
    }
