"""Which .py version's worker runs an API v2 request.

API v1 names its installed .py version, and its country package's version,
on every request it sends, for its own jobs and for API v2. The service runs
that version's worker and refuses a version it has none for; it never runs
the newest one instead. So deploying a newer .py version to the simulation
service changes nothing for the requests API v1 sends: they move to it when
API v1 is upgraded. A request naming no version runs on the manifest's
default, as API v1's own route runs its latest.

Every test here sends requests to the app with two .py versions deployed,
the newer one the manifest's default, as a deployment of a newer version
leaves them. The stores and Modal are faked; the manifest is read by the
service's own worker lookups.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from conftest import FakeBackend, make_settings
from economy_fixtures import economy_worker_version
from economy_rerun_fakes import (
    REPORT_ID,
    SIMULATION_ID,
    STORED_WINDOW,
    FakeRerunStore,
)
from economy_rerun_fakes import STORED_REPORT as STORED_ECONOMY_REPORT
from economy_service_fakes import (
    CREATED_AT,
    REPORT_BODY,
    SIMULATION_BODY,
    FakeCaller,
)
from fastapi.testclient import TestClient
from household_fixtures import (
    COUNTRY_PACKAGE_VERSIONS,
    POLICYENGINE_VERSION,
    manifest_store,
)
from household_report_fakes import HOUSEHOLD_REPORT_BODY, FakeHouseholdReportCaller
from policyengine_simulation_entry import app as app_module
from policyengine_simulation_entry import economy_workers, household_workers
from policyengine_simulation_entry.app import create_app
from policyengine_simulation_entry.economy_reruns import EconomyRerunService
from policyengine_simulation_entry.economy_submissions import ServiceSettings
from policyengine_simulation_entry.economy_workers import ManifestEconomyWorkers
from policyengine_simulation_entry.household_calculations import (
    HouseholdCalculationService,
)
from policyengine_simulation_entry.household_report_reruns import (
    HouseholdReportRerunService,
)
from policyengine_simulation_entry.household_run_calculations import (
    HouseholdRunCalculationService,
)
from policyengine_simulation_entry.household_workers import ManifestHouseholdWorkers
from policyengine_simulation_entry.reports_without_run import (
    HouseholdReportWithoutRunService,
    ReportWithoutRunService,
)
from test_budget_window_requests import WINDOW_BODY
from test_budget_window_submissions import FakeAdvancer
from test_household_calculations import FakeCaller as FakeHouseholdCaller
from test_household_calculations import FakeStore as FakeHouseholdJobStore
from test_household_routes import INLINE_SUBMISSION, SUBMISSION
from test_household_run_calculations import REPORT_ID as HOUSEHOLD_REPORT_ID
from test_household_run_calculations import (
    REPORT_RUN_ID,
    FakeCalculationCaller,
    FakeCalculationStore,
)
from test_household_run_calculations import STORED_REPORT as STORED_HOUSEHOLD_REPORT
from test_reports_without_run import (
    FakeEconomyStoreWithoutRun,
    FakeHouseholdStoreWithoutRun,
)

if TYPE_CHECKING:
    from types import ModuleType

    from httpx import Response
    from policyengine_simulation_persistence import ReportDefinition

# The version API v1 is deployed with, and one deployed to the simulation
# service after it, each with its own country packages.
API_V1_VERSION = POLICYENGINE_VERSION
NEWER_VERSION = "6.18.0"
NEWER_COUNTRY_PACKAGE_VERSIONS = {"us": "2.3.0", "uk": "2.175.0"}
API_V1_VERSIONS = {
    "policyengine_version": API_V1_VERSION,
    "country_package_version": COUNTRY_PACKAGE_VERSIONS["us"],
}
EXTRA_CALCULATIONS = {"variables": ["household_net_income"]}
PROOF_FIXTURES = (
    Path(__file__).resolve().parents[3]
    / "rules"
    / "fixtures"
    / "sim.entry.requests-run-on-the-named-version"
)


@dataclass
class DeployedService:
    """The app's services on fake stores, with two .py versions deployed.

    Each fake store records the .py version whose catalog a request read,
    and each fake caller the worker whose call it started.
    """

    report: ReportDefinition = STORED_ECONOMY_REPORT
    economy_rows: FakeRerunStore = field(init=False)
    economy_calls: FakeCaller = field(default_factory=FakeCaller)
    household_rows: FakeCalculationStore = field(default_factory=FakeCalculationStore)
    household_calls: FakeHouseholdReportCaller = field(
        default_factory=FakeHouseholdReportCaller
    )
    extra_calls: FakeCalculationCaller = field(default_factory=FakeCalculationCaller)
    job_rows: FakeHouseholdJobStore = field(default_factory=FakeHouseholdJobStore)
    job_calls: FakeHouseholdCaller = field(default_factory=FakeHouseholdCaller)
    economy_rows_without_run: FakeEconomyStoreWithoutRun = field(
        default_factory=FakeEconomyStoreWithoutRun
    )
    household_rows_without_run: FakeHouseholdStoreWithoutRun = field(
        default_factory=FakeHouseholdStoreWithoutRun
    )

    def __post_init__(self) -> None:
        """Store the report a re-run reads."""
        self.economy_rows = FakeRerunStore(report_definition=self.report)
        self.manifest = manifest_store(
            economy_worker_version(
                NEWER_VERSION, country_package_versions=NEWER_COUNTRY_PACKAGE_VERSIONS
            ),
            economy_worker_version(API_V1_VERSION),
        )

    def client(self, monkeypatch: pytest.MonkeyPatch) -> TestClient:
        """Return a client of the app built on these stores and callers."""
        economy_workers = ManifestEconomyWorkers(self.manifest)
        household_workers = ManifestHouseholdWorkers(self.manifest)
        service_settings = ServiceSettings(
            environment="staging", modal_environment="staging"
        )
        household_reports = HouseholdReportRerunService(
            store=self.household_rows,
            workers=household_workers,
            caller=self.household_calls,
        )
        built = {
            "household_calculations_for": HouseholdCalculationService(
                store=self.job_rows, workers=household_workers, caller=self.job_calls
            ),
            "household_reports_for": household_reports,
            "economy_submissions_for": EconomyRerunService(
                household_reports=household_reports,
                windows=FakeAdvancer(self.economy_rows),
                store=self.economy_rows,
                workers=economy_workers,
                caller=self.economy_calls,
                settings=service_settings,
                clock=lambda: CREATED_AT,
            ),
            "household_run_calculations_for": HouseholdRunCalculationService(
                store=self.household_rows,
                workers=household_workers,
                caller=self.extra_calls,
            ),
            "economy_reports_without_run_for": ReportWithoutRunService(
                windows=FakeAdvancer(self.economy_rows_without_run),
                store=self.economy_rows_without_run,
                workers=economy_workers,
                caller=self.economy_calls,
                settings=service_settings,
                clock=lambda: CREATED_AT,
            ),
            "household_reports_without_run_for": HouseholdReportWithoutRunService(
                store=self.household_rows_without_run,
                workers=household_workers,
                caller=self.household_calls,
            ),
        }
        for name, service in built.items():
            monkeypatch.setattr(
                app_module, name, lambda *_, _service=service, **__: _service
            )
        return TestClient(
            create_app(
                settings=make_settings(),
                backend=FakeBackend(),
                auth_dependency=lambda: None,
            )
        )

    def catalog_versions_read(self) -> set[str]:
        """Return each .py version whose catalog version a request read."""
        economy_reads = [
            read[0].policyengine_version
            for store in (self.economy_rows, self.economy_rows_without_run)
            for read in (
                *store.report_reads,
                *store.simulation_reads,
                *store.window_reads,
                *getattr(store, "rerun_reads", []),
            )
        ]
        household_reads = [
            read["policyengine_version"]
            for reads in (
                self.household_rows.reads,
                self.household_rows_without_run.reads,
                self.job_rows.reads,
                self.job_rows.catalog_reads,
            )
            for read in reads
        ]
        return {*economy_reads, *household_reads}

    def worker_versions_called(self) -> set[str]:
        """Return each .py version whose worker a request started a call on."""
        economy_calls = self.economy_calls
        return {
            *(
                call[0].policyengine_version
                for call in (
                    *economy_calls.report_runs,
                    *economy_calls.simulation_runs,
                    *economy_calls.cliff_calculations,
                )
            ),
            *(
                call[0].bundle.policyengine_version
                for call in (*self.household_calls.calls, *self.extra_calls.calls)
            ),
            *(
                call["worker"].bundle.policyengine_version
                for call in self.job_calls.calls
            ),
        }


@dataclass(frozen=True)
class CalculationRequest:
    """One request that calculates, or chooses the catalog a report is keyed on."""

    path: str
    body: dict[str, Any]
    # The stored report a re-run or extra calculation names.
    report: ReportDefinition = STORED_ECONOMY_REPORT
    starts_a_call: bool = True


REQUESTS = {
    "stored household": CalculationRequest("/household-calculations", SUBMISSION),
    "household in the request": CalculationRequest(
        "/household-calculations", INLINE_SUBMISSION
    ),
    "simulation": CalculationRequest("/simulations", SIMULATION_BODY),
    "economy report": CalculationRequest("/reports", REPORT_BODY),
    "budget window": CalculationRequest("/reports", WINDOW_BODY),
    "household report": CalculationRequest("/reports", HOUSEHOLD_REPORT_BODY),
    "economy report's re-run": CalculationRequest(f"/reports/{REPORT_ID}/runs", {}),
    "budget window's re-run": CalculationRequest(
        f"/reports/{REPORT_ID}/runs", {}, report=STORED_WINDOW
    ),
    "household report's re-run": CalculationRequest(
        f"/reports/{HOUSEHOLD_REPORT_ID}/runs", {}, report=STORED_HOUSEHOLD_REPORT
    ),
    "simulation's re-run": CalculationRequest(f"/simulations/{SIMULATION_ID}/runs", {}),
    "household run's extra calculations": CalculationRequest(
        f"/reports/{HOUSEHOLD_REPORT_ID}/runs/{REPORT_RUN_ID}/household-calculations",
        EXTRA_CALCULATIONS,
        report=STORED_HOUSEHOLD_REPORT,
    ),
    "economy report without a run": CalculationRequest(
        "/reports/without-run",
        {**REPORT_BODY, "include_cliffs": False},
        starts_a_call=False,
    ),
    "budget window without a run": CalculationRequest(
        "/reports/without-run", WINDOW_BODY, starts_a_call=False
    ),
    "household report without a run": CalculationRequest(
        "/reports/without-run", HOUSEHOLD_REPORT_BODY, starts_a_call=False
    ),
}
every_request = pytest.mark.parametrize(
    "request_sent", REQUESTS.values(), ids=REQUESTS.keys()
)


def _send(
    monkeypatch: pytest.MonkeyPatch,
    request_sent: CalculationRequest,
    versions: dict[str, str],
) -> tuple[DeployedService, Response]:
    """Send the request naming ``versions``; return the service and its answer."""
    deployed = DeployedService(report=request_sent.report)
    with deployed.client(monkeypatch) as client:
        answer = client.post(request_sent.path, json={**request_sent.body, **versions})
    return deployed, answer


def _assert_runs_on_the_version_named(
    monkeypatch: pytest.MonkeyPatch, request_sent: CalculationRequest
) -> None:
    deployed, answer = _send(monkeypatch, request_sent, API_V1_VERSIONS)

    assert answer.status_code in {201, 202}, answer.text
    assert deployed.catalog_versions_read() == {API_V1_VERSION}
    assert deployed.worker_versions_called() == (
        {API_V1_VERSION} if request_sent.starts_a_call else set()
    )


def _assert_a_version_with_no_worker_is_refused(
    monkeypatch: pytest.MonkeyPatch, request_sent: CalculationRequest
) -> None:
    deployed, answer = _send(
        monkeypatch, request_sent, {"policyengine_version": "6.16.0"}
    )

    assert answer.status_code == 400, answer.text
    assert answer.json()["code"] == "unknown_policyengine_version"
    assert "6.16.0" in answer.json()["detail"]
    assert deployed.catalog_versions_read() == set()
    assert deployed.worker_versions_called() == set()


@every_request
def test_a_newer_deployed_version_changes_nothing_for_a_request_naming_its_own(
    monkeypatch, request_sent
) -> None:
    """The newer version is the default, and API v1's requests still run on API v1's."""
    _assert_runs_on_the_version_named(monkeypatch, request_sent)


@every_request
def test_a_version_with_no_worker_is_refused_and_never_replaced(
    monkeypatch, request_sent
) -> None:
    _assert_a_version_with_no_worker_is_refused(monkeypatch, request_sent)


def _worker_choices(fixture_name: str) -> ModuleType:
    """Return a proof fixture's module, whose functions each choose a worker."""
    path = PROOF_FIXTURES / fixture_name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("request_name", ["economy report", "household report"])
def test_rule_proof_requests_run_on_the_named_version(
    monkeypatch, request_name
) -> None:
    """Proof for rule sim.entry.requests-run-on-the-named-version."""
    request_sent = REQUESTS[request_name]
    bad = _worker_choices("bad_worker_choice.py")
    good = _worker_choices("good_worker_choice.py")

    def use(choose_worker: object) -> None:
        for module in (economy_workers, household_workers):
            monkeypatch.setattr(module, "requested_worker", choose_worker)

    use(bad.always_the_default)
    with pytest.raises(AssertionError):
        _assert_runs_on_the_version_named(monkeypatch, request_sent)

    use(bad.the_default_when_unknown)
    with pytest.raises(AssertionError):
        _assert_a_version_with_no_worker_is_refused(monkeypatch, request_sent)

    use(good.the_named_version)
    _assert_runs_on_the_version_named(monkeypatch, request_sent)
    _assert_a_version_with_no_worker_is_refused(monkeypatch, request_sent)


def test_a_country_package_version_alone_is_checked_against_the_default(
    monkeypatch,
) -> None:
    """It never runs on the default's country package when it names another."""
    household = REQUESTS["stored household"]

    _, matching = _send(
        monkeypatch,
        household,
        {"country_package_version": NEWER_COUNTRY_PACKAGE_VERSIONS["us"]},
    )
    refused_by, refused = _send(
        monkeypatch,
        household,
        {"country_package_version": COUNTRY_PACKAGE_VERSIONS["us"]},
    )

    assert matching.status_code == 202, matching.text
    assert refused.status_code == 400, refused.text
    assert refused.json()["code"] == "country_package_version_mismatch"
    assert refused_by.worker_versions_called() == set()


@every_request
def test_a_country_package_version_of_another_release_is_refused(
    monkeypatch, request_sent
) -> None:
    """As API v1's route refuses a version its named .py release doesn't hold."""
    deployed, answer = _send(
        monkeypatch,
        request_sent,
        {
            "policyengine_version": API_V1_VERSION,
            "country_package_version": NEWER_COUNTRY_PACKAGE_VERSIONS["us"],
        },
    )

    assert answer.status_code == 400, answer.text
    assert answer.json()["code"] == "country_package_version_mismatch"
    assert deployed.catalog_versions_read() == set()
    assert deployed.worker_versions_called() == set()


@pytest.mark.parametrize(
    "request_sent",
    [
        request_sent
        for name, request_sent in REQUESTS.items()
        # The stored run is API v1's version's, so the default refuses it.
        if name != "household run's extra calculations"
    ],
    ids=[name for name in REQUESTS if name != "household run's extra calculations"],
)
def test_a_request_naming_no_version_runs_on_the_default(
    monkeypatch, request_sent
) -> None:
    deployed, answer = _send(monkeypatch, request_sent, {})

    assert answer.status_code in {201, 202}, answer.text
    assert deployed.catalog_versions_read() == {NEWER_VERSION}
    assert deployed.worker_versions_called() == (
        {NEWER_VERSION} if request_sent.starts_a_call else set()
    )


def test_every_calculating_route_takes_both_versions_and_requires_neither() -> None:
    """Each POST route's every body, so a new route or body can't leave them out.

    API v1's own routes, under ``/simulate``, name them as the gateway does.
    """
    document = create_app().openapi()
    schemas = document["components"]["schemas"]
    bodies_by_path = {
        path: operations["post"].get("requestBody")
        for path, operations in document["paths"].items()
        if "post" in operations
        and not path.startswith("/simulate/")
        and path != "/ping"
    }

    assert bodies_by_path.keys() >= {"/reports", "/simulations"}
    for path, body in bodies_by_path.items():
        assert body is not None, f"{path} takes no body, so no version"
        schema = body["content"]["application/json"]["schema"]
        variants = schema.get("oneOf") or schema.get("anyOf") or [schema]
        names = [
            variant["$ref"].rsplit("/", 1)[-1]
            for variant in variants
            if variant != {"type": "null"}
        ]
        assert names, path
        for name in names:
            versions = {"policyengine_version", "country_package_version"}
            assert versions <= set(schemas[name]["properties"]), (path, name)
            assert versions.isdisjoint(schemas[name].get("required", [])), (path, name)


def test_a_reports_definition_and_stored_options_hold_no_version(monkeypatch) -> None:
    """The version is the run's, so one report can have a run on each.

    The report is found by its definition. The persistence library's tests
    run the lookup and the runs on a database.
    """
    deployed = DeployedService()
    with deployed.client(monkeypatch) as client:
        for versions in (
            API_V1_VERSIONS,
            {
                "policyengine_version": NEWER_VERSION,
                "country_package_version": NEWER_COUNTRY_PACKAGE_VERSIONS["us"],
            },
        ):
            assert (
                client.post("/reports", json={**REPORT_BODY, **versions}).status_code
                == 201
            )

    on_api_v1s, on_the_newer = deployed.economy_rows.reports
    assert on_api_v1s.definition == on_the_newer.definition
    assert on_api_v1s.inputs == on_the_newer.inputs
    assert [
        report.versions.policyengine_version for report in (on_api_v1s, on_the_newer)
    ] == [API_V1_VERSION, NEWER_VERSION]


def test_a_household_job_keeps_its_versions_out_of_its_stored_options(
    monkeypatch,
) -> None:
    """The job's own columns hold the versions it ran on."""
    for body in (SUBMISSION, INLINE_SUBMISSION):
        deployed, answer = _send(
            monkeypatch,
            replace(REQUESTS["stored household"], body=body),
            API_V1_VERSIONS,
        )

        assert answer.status_code == 202, answer.text
        (job,) = deployed.job_rows.created
        assert job.policyengine_version == API_V1_VERSION
        assert job.country_package_version == COUNTRY_PACKAGE_VERSIONS["us"]
        assert API_V1_VERSIONS.keys().isdisjoint(job.request_data)
