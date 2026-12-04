"""Creating a report and its simulations by key without a run (D4 · 0).

``POST /reports/without-run`` takes ``POST /reports``' body, reads the
version manifest and the catalog as ``POST /reports`` does, and finds or
creates the report and its simulations by the same key, starting nothing:
API v1's one-time migration creates its reports this way, and app v3
starts a report's first run when someone opens it. The services' stores and
Modal calls are faked here; the stores' writes are tested against
PostgreSQL in the persistence library.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, NoReturn
from uuid import UUID

import pytest
from conftest import FakeBackend, make_settings
from economy_service_fakes import (
    CREATED_AT,
    REPORT_BODY,
    FakeCaller,
    FakeWorkers,
    numbered_ids,
    report_request,
)
from fastapi.testclient import TestClient
from household_report_fakes import (
    HOUSEHOLD_REPORT_BODY,
    FakeHouseholdReportCaller,
    FakeHouseholdReportStore,
    FakeHouseholdWorkers,
    household_report_request,
    household_report_service,
)
from policyengine_simulation_entry import app as app_module
from policyengine_simulation_entry import budget_window_submissions
from policyengine_simulation_entry.app import create_app
from policyengine_simulation_entry.budget_window_api_models import (
    BudgetWindowReportRequest,
)
from policyengine_simulation_entry.economy_api_models import EconomyReportRequest
from policyengine_simulation_entry.economy_submission_errors import (
    EconomySubmissionOutcomeUnknownError,
    EconomySubmissionUnavailableError,
    EconomySubmissionUnprocessableError,
    UnprocessableReason,
)
from policyengine_simulation_entry.economy_submissions import ServiceSettings
from policyengine_simulation_entry.household_report_api_models import (
    HouseholdReportRequest,
)
from policyengine_simulation_entry.household_workers import (
    VersionManifestUnavailableError,
)
from policyengine_simulation_entry.report_without_run_api_models import (
    ReportWithoutRunCreated,
    ReportWithoutRunYear,
)
from policyengine_simulation_entry.reports_without_run import (
    HouseholdReportWithoutRunService,
    ReportWithoutRunService,
    economy_reports_without_run_for,
    household_reports_without_run_for,
)
from policyengine_simulation_entry.simulation_database import SimulationDatabase
from policyengine_simulation_persistence import (
    FoundBudgetWindowWithoutRun,
    FoundReportWithoutRun,
    KeyedBudgetWindowWithoutRun,
    KeyedEconomyReportWithoutRun,
    KeyedHouseholdReportWithoutRun,
)
from test_budget_window_requests import WINDOW_BODY
from test_budget_window_submissions import FakeAdvancer, FakeWindowStore

PATH = "/reports/without-run"
REPORT_ID = UUID("00000000-0000-4000-8000-0000000000a1")
BASELINE_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000a2")
REFORM_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000a3")
ECONOMY_ANSWER = ReportWithoutRunCreated(
    report_id=REPORT_ID,
    report_type="economy",
    baseline_simulation_id=BASELINE_SIMULATION_ID,
    reform_simulation_id=REFORM_SIMULATION_ID,
)
WINDOW_ANSWER = ReportWithoutRunCreated(
    report_id=REPORT_ID,
    report_type="budget_window",
    baseline_simulation_id=BASELINE_SIMULATION_ID,
    reform_simulation_id=REFORM_SIMULATION_ID,
    years=[
        ReportWithoutRunYear(
            year=2026,
            baseline_simulation_id=BASELINE_SIMULATION_ID,
            reform_simulation_id=REFORM_SIMULATION_ID,
        )
    ],
)
HOUSEHOLD_ANSWER = ReportWithoutRunCreated(
    report_id=REPORT_ID,
    report_type="household",
    baseline_simulation_id=BASELINE_SIMULATION_ID,
    reform_simulation_id=None,
)


@dataclass
class FakeEconomyStoreWithoutRun(FakeWindowStore):
    """Also finds or creates reports and windows by key without a run."""

    reports_without_run: list[KeyedEconomyReportWithoutRun] = field(
        default_factory=list
    )
    windows_without_run: list[KeyedBudgetWindowWithoutRun] = field(default_factory=list)

    def find_or_create_report_without_run(
        self, report: KeyedEconomyReportWithoutRun
    ) -> FoundReportWithoutRun:
        if self.create_failure is not None:
            raise self.create_failure
        self.reports_without_run.append(report)
        return FoundReportWithoutRun(
            report_id=report.report_id,
            report_inserted=True,
            baseline_simulation_id=report.baseline_simulation_id,
            reform_simulation_id=report.reform_simulation_id,
        )

    def find_or_create_budget_window_without_run(
        self, window: KeyedBudgetWindowWithoutRun
    ) -> FoundBudgetWindowWithoutRun:
        if self.create_failure is not None:
            raise self.create_failure
        self.windows_without_run.append(window)
        return FoundBudgetWindowWithoutRun(
            report_id=window.report_id, report_inserted=True, years=window.years
        )


@dataclass
class FakeHouseholdStoreWithoutRun(FakeHouseholdReportStore):
    """Also finds or creates household reports by key without a run."""

    reports_without_run: list[KeyedHouseholdReportWithoutRun] = field(
        default_factory=list
    )

    def find_or_create_report_without_run(
        self, report: KeyedHouseholdReportWithoutRun
    ) -> FoundReportWithoutRun:
        if self.create_failure is not None:
            raise self.create_failure
        self.reports_without_run.append(report)
        return FoundReportWithoutRun(
            report_id=report.report_id,
            report_inserted=True,
            baseline_simulation_id=report.baseline_simulation_id,
            reform_simulation_id=report.reform_simulation_id,
        )


def _economy_service(
    store: FakeEconomyStoreWithoutRun,
    *,
    workers: FakeWorkers | None = None,
    caller: FakeCaller | None = None,
    advancer: FakeAdvancer | None = None,
) -> ReportWithoutRunService:
    return ReportWithoutRunService(
        windows=advancer or FakeAdvancer(store),
        store=store,
        workers=workers or FakeWorkers(),
        caller=caller or FakeCaller(),
        settings=ServiceSettings(environment="staging", modal_environment="staging"),
        call_start_timeout_seconds=0.05,
        new_id=numbered_ids(),
        clock=lambda: CREATED_AT,
    )


def _household_service(
    store: FakeHouseholdStoreWithoutRun,
    *,
    caller: FakeHouseholdReportCaller | None = None,
) -> HouseholdReportWithoutRunService:
    return HouseholdReportWithoutRunService(
        store=store,
        workers=FakeHouseholdWorkers(),
        caller=caller or FakeHouseholdReportCaller(),
        call_start_timeout_seconds=0.05,
        new_id=numbered_ids(),
    )


def _window_request() -> BudgetWindowReportRequest:
    return BudgetWindowReportRequest.model_validate(WINDOW_BODY)


def test_an_economy_report_without_a_run_is_keyed_as_a_create_with_one_is() -> None:
    store = FakeEconomyStoreWithoutRun()
    caller = FakeCaller()
    store_with_run = FakeEconomyStoreWithoutRun()

    created = asyncio.run(
        _economy_service(store, caller=caller).create_report_without_run(
            report_request(), request_id="request"
        )
    )
    asyncio.run(
        _economy_service(store_with_run).submit_report(
            report_request(), request_id="request", observability_context=None
        )
    )

    (report,) = store.reports_without_run
    (report_with_run,) = store_with_run.reports
    expected = report_with_run.without_run
    assert (
        report.definition,
        report.tax_benefit_model_id,
        report.population,
        report.inputs,
    ) == (
        expected.definition,
        expected.tax_benefit_model_id,
        expected.population,
        expected.inputs,
    )
    # The catalog is read for the manifest's default worker, as a create's is.
    assert [request for request, _ in store.report_reads] == [
        request for request, _ in store_with_run.report_reads
    ]
    assert created == ReportWithoutRunCreated(
        report_id=report.report_id,
        report_type="economy",
        baseline_simulation_id=report.baseline_simulation_id,
        reform_simulation_id=report.reform_simulation_id,
    )
    assert "years" not in created.model_dump(mode="json")
    assert store.reports == []
    assert (caller.report_runs, caller.simulation_runs, caller.cliff_calculations) == (
        [],
        [],
        [],
    )


def test_a_report_without_a_run_asking_for_cliffs_is_refused_before_any_read() -> None:
    store = FakeEconomyStoreWithoutRun()
    workers = FakeWorkers(failure=AssertionError("the manifest was read"))

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        asyncio.run(
            _economy_service(store, workers=workers).create_report_without_run(
                report_request(include_cliffs=True), request_id="request"
            )
        )

    assert refused.value.code == "cliffs_not_available"
    (reason,) = refused.value.reasons
    assert reason.loc == ("body", "include_cliffs")
    assert (store.report_reads, store.reports_without_run) == ([], [])


def test_a_household_report_without_a_run_listing_variables_is_refused() -> None:
    """A list is recorded on a run, and none is created, as cliffs are refused."""
    store = FakeHouseholdStoreWithoutRun()

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        asyncio.run(
            _household_service(store).create_report_without_run(
                household_report_request(variables=["household_net_income"])
            )
        )

    assert refused.value.code == "variables_not_available"
    (reason,) = refused.value.reasons
    assert reason.loc == ("body", "variables")
    assert (store.reads, store.reports_without_run) == ([], [])


def test_a_report_without_a_run_needs_the_version_manifest() -> None:
    store = FakeEconomyStoreWithoutRun()
    workers = FakeWorkers(failure=VersionManifestUnavailableError("unreadable"))

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        asyncio.run(
            _economy_service(store, workers=workers).create_report_without_run(
                report_request(), request_id="request"
            )
        )

    assert unavailable.value.code == "manifest_unavailable"
    assert (store.report_reads, store.reports_without_run) == ([], [])


def test_a_budget_window_without_a_run_answers_each_years_simulations() -> None:
    store = FakeEconomyStoreWithoutRun()
    caller = FakeCaller()
    advancer = FakeAdvancer(store)
    store_with_run = FakeEconomyStoreWithoutRun()

    created = asyncio.run(
        _economy_service(
            store, caller=caller, advancer=advancer
        ).create_report_without_run(_window_request(), request_id="request")
    )
    asyncio.run(
        _economy_service(store_with_run).submit_budget_window(
            _window_request(), request_id="request", observability_context=None
        )
    )

    (window,) = store.windows_without_run
    (window_with_run,) = store_with_run.windows
    assert window.definition == window_with_run.without_run.definition
    assert [year.year for year in window.years] == list(_window_request().years)
    first_year = window.years[0]
    assert created == ReportWithoutRunCreated(
        report_id=window.report_id,
        report_type="budget_window",
        baseline_simulation_id=first_year.baseline_simulation_id,
        reform_simulation_id=first_year.reform_simulation_id,
        years=[
            ReportWithoutRunYear(
                year=year.year,
                baseline_simulation_id=year.baseline_simulation_id,
                reform_simulation_id=year.reform_simulation_id,
            )
            for year in window.years
        ],
    )
    assert (store.windows, advancer.advances, caller.report_runs) == ([], [], [])


def test_a_budget_window_without_a_run_checks_its_first_years_calculation(
    monkeypatch,
) -> None:
    """Review round 1: refused before writing, as POST /reports refuses it."""
    store = FakeEconomyStoreWithoutRun()

    def refuse_the_calculation(*_arguments: Any, **_keywords: Any) -> NoReturn:
        message = "the first year's calculation cannot be built"
        raise ValueError(message)

    monkeypatch.setattr(
        budget_window_submissions, "report_run_calculation", refuse_the_calculation
    )

    with pytest.raises(ValueError, match="cannot be built"):
        asyncio.run(
            _economy_service(store).create_report_without_run(
                _window_request(), request_id="request"
            )
        )

    assert store.windows_without_run == []


@pytest.mark.parametrize("sides", ["baseline_and_reform", "baseline_alone"])
def test_a_household_report_without_a_run_is_keyed_as_a_create_with_one_is(
    sides: str,
) -> None:
    changes: dict[str, Any] = {} if sides == "baseline_and_reform" else {"reform": None}
    store = FakeHouseholdStoreWithoutRun()
    caller = FakeHouseholdReportCaller()
    store_with_run = FakeHouseholdStoreWithoutRun()

    created = asyncio.run(
        _household_service(store, caller=caller).create_report_without_run(
            household_report_request(**changes)
        )
    )
    asyncio.run(
        household_report_service(store_with_run).submit_report(
            household_report_request(**changes), observability_context=None
        )
    )

    (report,) = store.reports_without_run
    (report_with_run,) = store_with_run.keyed_reports
    assert report.definition == report_with_run.without_run.definition
    assert (report.tax_benefit_model_id, report.tax_benefit_model_version_id) == (
        report_with_run.tax_benefit_model_id,
        report_with_run.tax_benefit_model_version_id,
    )
    assert created == ReportWithoutRunCreated(
        report_id=report.report_id,
        report_type="household",
        baseline_simulation_id=report.baseline_simulation_id,
        reform_simulation_id=report.reform_simulation_id,
    )
    assert (created.reform_simulation_id is None) is (sides == "baseline_alone")
    assert (store.keyed_reports, caller.calls) == ([], [])


def _raise(failure: Exception) -> NoReturn:
    raise failure


@dataclass
class FakeReportsWithoutRun:
    """Records each report created without a run, and answers as told."""

    answer: ReportWithoutRunCreated
    failure: Exception | None = None
    requests: list[Any] = field(default_factory=list)
    request_ids: list[str | None] = field(default_factory=list)

    async def create_report_without_run(
        self, request: Any, *, request_id: str | None = None
    ) -> ReportWithoutRunCreated:
        self.requests.append(request)
        self.request_ids.append(request_id)
        if self.failure is not None:
            _raise(self.failure)
        return self.answer


@pytest.fixture
def client_for(monkeypatch):
    """Return a function building a client whose app uses these services.

    None leaves that service unconfigured.
    """

    def build(
        economy: FakeReportsWithoutRun | None,
        household: FakeReportsWithoutRun | None = None,
    ) -> TestClient:
        monkeypatch.setattr(
            app_module,
            "economy_reports_without_run_for",
            lambda settings, database: economy,
        )
        monkeypatch.setattr(
            app_module,
            "household_reports_without_run_for",
            lambda settings, database: household,
        )
        return TestClient(
            create_app(
                settings=make_settings(),
                backend=FakeBackend(),
                auth_dependency=lambda: None,
            )
        )

    return build


@pytest.mark.parametrize(
    ("body", "request_type", "answer"),
    [
        (REPORT_BODY | {"include_cliffs": False}, EconomyReportRequest, ECONOMY_ANSWER),
        (WINDOW_BODY, BudgetWindowReportRequest, WINDOW_ANSWER),
    ],
    ids=["economy", "budget_window"],
)
def test_a_report_without_a_run_answers_201_with_its_simulations(
    client_for,
    body: dict[str, Any],
    request_type: type,
    answer: ReportWithoutRunCreated,
) -> None:
    economy = FakeReportsWithoutRun(answer=answer)

    with client_for(economy) as client:
        result = client.post(PATH, json=body)

    assert result.status_code == 201
    assert result.json() == answer.model_dump(mode="json")
    (request,) = economy.requests
    assert isinstance(request, request_type)
    # The window's first year's calculation is checked with the call's
    # request ID, as POST /reports checks it.
    (request_id,) = economy.request_ids
    assert isinstance(request_id, str)


def test_a_household_report_without_a_run_answers_201_with_its_simulations(
    client_for,
) -> None:
    household = FakeReportsWithoutRun(answer=HOUSEHOLD_ANSWER)

    with client_for(FakeReportsWithoutRun(answer=ECONOMY_ANSWER), household) as client:
        result = client.post(PATH, json=HOUSEHOLD_REPORT_BODY)

    assert result.status_code == 201
    assert result.json() == HOUSEHOLD_ANSWER.model_dump(mode="json")
    assert result.json()["reform_simulation_id"] is None
    (request,) = household.requests
    assert isinstance(request, HouseholdReportRequest)


@pytest.mark.parametrize(
    "body", [REPORT_BODY, HOUSEHOLD_REPORT_BODY], ids=["economy", "household"]
)
def test_a_report_without_a_run_answers_503_when_not_configured(
    client_for, body: dict[str, Any]
) -> None:
    with client_for(None, None) as client:
        result = client.post(PATH, json=body)

    assert result.status_code == 503
    assert result.json()["code"] == "not_configured"
    assert result.headers["Retry-After"]


@pytest.mark.parametrize(
    ("failure", "status_code", "code"),
    [
        (
            EconomySubmissionUnprocessableError(
                code="cliffs_not_available",
                reasons=(
                    UnprocessableReason(
                        loc=("body", "include_cliffs"),
                        msg="A report without a run calculates no cliff impacts.",
                        type="cliffs_not_available",
                    ),
                ),
            ),
            422,
            "cliffs_not_available",
        ),
        (
            EconomySubmissionUnavailableError(
                code="manifest_unavailable",
                detail="The v2 version manifest could not be read.",
            ),
            503,
            "manifest_unavailable",
        ),
        (
            EconomySubmissionOutcomeUnknownError(
                "report", error_type="OperationalError"
            ),
            500,
            "internal_error",
        ),
    ],
    ids=["cliffs", "manifest", "outcome_unknown"],
)
def test_a_report_without_a_run_answers_its_services_refusals(
    client_for, failure: Exception, status_code: int, code: str
) -> None:
    economy = FakeReportsWithoutRun(answer=ECONOMY_ANSWER, failure=failure)

    with client_for(economy) as client:
        result = client.post(PATH, json=REPORT_BODY)

    assert result.status_code == status_code
    assert result.json()["code"] == code


DATABASE_URL = "postgresql://simulation_service:secret@db.example:5432/postgres"


def test_a_configured_service_builds_its_services_without_a_run_apart() -> None:
    """Review round 1: built apart from the services that create runs.

    Nothing reaches the database or Modal until the first request.
    """
    settings = make_settings(
        simulation_database_url=DATABASE_URL, v2_modal_environment="staging"
    )
    database = SimulationDatabase.from_url(DATABASE_URL)
    try:
        economy = economy_reports_without_run_for(settings, database)
        household = household_reports_without_run_for(settings, database)
        economy_with_runs = app_module.economy_submissions_for(settings, database)
        household_with_runs = app_module.household_reports_for(settings, database)
    finally:
        database.dispose()

    assert isinstance(economy, ReportWithoutRunService)
    assert isinstance(household, HouseholdReportWithoutRunService)
    assert not isinstance(economy_with_runs, ReportWithoutRunService)
    assert not isinstance(household_with_runs, HouseholdReportWithoutRunService)


@pytest.mark.parametrize(
    "settings_changes",
    [
        {},
        {"simulation_database_url": DATABASE_URL},
        {"v2_modal_environment": "staging"},
    ],
    ids=["neither", "database_only", "environment_only"],
)
def test_without_its_database_and_v2_environment_no_service_without_a_run_is_built(
    settings_changes: dict[str, str],
) -> None:
    settings = make_settings(**settings_changes)
    database = SimulationDatabase.from_url(DATABASE_URL)
    try:
        built = (
            economy_reports_without_run_for(settings, database),
            household_reports_without_run_for(settings, database),
        )
    finally:
        database.dispose()

    assert built == (None, None)
