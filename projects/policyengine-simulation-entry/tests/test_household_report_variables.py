"""The variables a household report's runs calculate (D2 · 3b).

A household report's create or re-run may list the variables to calculate;
without a list, each side calculates every variable, as before. The
service records the list, sorted, with each side's simulation run the
request inserts (the store's write is tested in the persistence library),
and each side's household contract request lists the variables instead of
adding every missing one. An economy or budget-window report's re-run
calculates no household variables, so listing them is refused.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from economy_rerun_fakes import (
    BASELINE_SIMULATION_ID,
    REFORM_SIMULATION_ID,
    REPORT_ID,
    STORED_REPORT,
    STORED_WINDOW,
    FakeRerunStore,
    rerun_service,
)
from economy_service_fakes import FakeCaller
from household_report_fakes import (
    HOUSEHOLD_ID,
    POLICY_ID,
    FakeHouseholdReportCaller,
    FakeHouseholdReportStore,
    household_report_request,
    household_report_service,
    household_rerun_service,
)
from policyengine_simulation_contract.household_report_execution import (
    HouseholdReportRunCalculation,
)
from policyengine_simulation_entry.economy_api_models import ReportRerunRequest
from policyengine_simulation_entry.economy_submission_errors import (
    EconomySubmissionUnprocessableError,
)
from policyengine_simulation_persistence import (
    ReportDefinition,
    SideDefinition,
    SimulationChoice,
)
from pydantic import ValidationError

LISTED = ["household_net_income", "employment_income", "age"]
RECORDED = ("age", "employment_income", "household_net_income")
CONTEXT = {"observability_id": "observed"}
STORED_HOUSEHOLD_REPORT = ReportDefinition(
    id=REPORT_ID,
    country="us",
    kind="household",
    year=2026,
    region_code=None,
    dataset_name=None,
    inputs={},
    baseline=SideDefinition(
        simulation_id=BASELINE_SIMULATION_ID,
        choice=SimulationChoice(policy_id=None, dynamic_id=None),
    ),
    reform=SideDefinition(
        simulation_id=REFORM_SIMULATION_ID,
        choice=SimulationChoice(policy_id=POLICY_ID, dynamic_id=None),
    ),
    household_id=HOUSEHOLD_ID,
    keyed=True,
)


def _submit(service, request):
    return asyncio.run(service.submit_report(request, observability_context=CONTEXT))


def _rerun(service, request: ReportRerunRequest):
    return asyncio.run(
        service.rerun_report(
            REPORT_ID, request, request_id="observed", observability_context=CONTEXT
        )
    )


def test_a_household_report_may_list_the_variables_to_calculate() -> None:
    assert household_report_request(variables=LISTED).variables == tuple(LISTED)
    assert household_report_request().variables is None
    assert ReportRerunRequest(variables=LISTED).variables == tuple(LISTED)
    assert ReportRerunRequest().variables is None


@pytest.mark.parametrize(
    "variables",
    [[], ["age", "age"], [""], ["age\x00"]],
    ids=["empty", "repeated", "unnamed", "nul"],
)
def test_an_empty_or_repeated_variable_list_is_refused(variables) -> None:
    """Both tables refuse an empty list, and the contract a repeated name.

    A name with a NUL character is refused as ``/v2/household-calculations``
    refuses it (Anthony's answer to D2 · 3c's decision 2).
    """
    with pytest.raises(ValidationError) as refused_create:
        household_report_request(variables=variables)
    with pytest.raises(ValidationError) as refused_rerun:
        ReportRerunRequest(variables=variables)

    for refused in (refused_create, refused_rerun):
        ((location, error_type),) = {
            (error["loc"][0], error["type"]) for error in refused.value.errors()
        }
        # The list itself is refused, not an unknown field.
        assert location == "variables"
        assert error_type != "extra_forbidden"


def test_a_listed_report_records_its_variables_and_each_side_calculates_them():
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()

    _submit(
        household_report_service(store, caller=caller),
        household_report_request(variables=LISTED),
    )

    (report,) = store.keyed_reports
    assert report.variables == RECORDED
    ((_, payload, _, _),) = caller.calls
    for side in ("baseline", "reform"):
        assert payload[side]["variables"] == list(RECORDED)
        assert payload[side]["add_missing_variables"] is False
    HouseholdReportRunCalculation.model_validate(payload)


def test_a_report_without_a_list_records_none_and_calculates_every_variable():
    store = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()

    _submit(household_report_service(store, caller=caller), household_report_request())

    (report,) = store.keyed_reports
    assert report.variables is None
    ((_, payload, _, _),) = caller.calls
    for side in ("baseline", "reform"):
        assert "variables" not in payload[side]
        assert payload[side]["add_missing_variables"] is True


@pytest.mark.parametrize("force", [False, True])
def test_a_household_reports_rerun_records_and_calculates_its_listed_variables(
    force,
) -> None:
    households = FakeHouseholdReportStore()
    caller = FakeHouseholdReportCaller()
    service = rerun_service(
        FakeRerunStore(report_definition=STORED_HOUSEHOLD_REPORT),
        household_reports=household_rerun_service(households, caller=caller),
    )

    _rerun(service, ReportRerunRequest(force=force, variables=LISTED))

    (rerun,) = households.report_reruns
    assert (rerun.forced, rerun.variables) == (force, RECORDED)
    ((_, payload, _, _),) = caller.calls
    for side in ("baseline", "reform"):
        assert payload[side]["variables"] == list(RECORDED)
        assert payload[side]["add_missing_variables"] is False


def test_a_household_reports_rerun_without_a_list_records_none() -> None:
    households = FakeHouseholdReportStore()
    service = rerun_service(
        FakeRerunStore(report_definition=STORED_HOUSEHOLD_REPORT),
        household_reports=household_rerun_service(households),
    )

    _rerun(service, ReportRerunRequest())

    (rerun,) = households.report_reruns
    assert rerun.variables is None


@pytest.mark.parametrize(
    "stored",
    [STORED_REPORT, STORED_WINDOW],
    ids=["economy", "budget-window"],
)
def test_a_rerun_listing_variables_of_a_report_without_households_is_refused(
    stored,
) -> None:
    store = FakeRerunStore(report_definition=stored)
    caller = FakeCaller()

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _rerun(
            rerun_service(store, caller=caller), ReportRerunRequest(variables=LISTED)
        )

    assert refused.value.code == "variables_not_available"
    ((reason,),) = (refused.value.reasons,)
    assert (reason.loc, reason.type) == (
        ("body", "variables"),
        "variables_not_available",
    )
    assert (store.rerun_reads, store.report_reruns, store.windows) == ([], [], [])
    assert caller.report_runs == []


def test_a_household_report_without_keys_records_its_list_on_its_forced_runs():
    """A report created before keys is always re-run as forced runs."""
    households = FakeHouseholdReportStore()
    service = rerun_service(
        FakeRerunStore(report_definition=replace(STORED_HOUSEHOLD_REPORT, keyed=False)),
        household_reports=household_rerun_service(households),
    )

    _rerun(service, ReportRerunRequest(variables=LISTED))

    (rerun,) = households.report_reruns
    assert (rerun.forced, rerun.variables) == (True, RECORDED)
