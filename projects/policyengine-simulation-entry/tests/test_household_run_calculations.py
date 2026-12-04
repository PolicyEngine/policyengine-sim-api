"""Extra calculations of a household report run's simulation runs (D2 · 3b).

``POST /reports/{report_id}/runs/{report_run_id}/household-calculations``
finds, for each distinct side's simulation run, the extra calculation of
the same variables and axes that hasn't failed, or inserts one pending and
starts one household function call for it. The store and Modal are faked
here; the store's own reads and writes are tested in the persistence
library.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
from typing import Any
from uuid import UUID

import pytest
from conftest import FakeBackend, make_settings
from fastapi.testclient import TestClient
from household_report_fakes import (
    HOUSEHOLD_ID,
    POLICY_ID,
    REFORM,
    SITUATION,
    FakeHouseholdReportStore,
    FakeHouseholdWorkers,
    manifest_household_worker,
    numbered_ids,
)
from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionRequest,
)
from policyengine_simulation_entry import app as app_module
from policyengine_simulation_entry.app import create_app
from policyengine_simulation_entry.economy_submission_errors import (
    EconomyRecordNotFoundError,
    EconomyRerunConflictError,
    EconomySubmissionUnavailableError,
    EconomySubmissionUnprocessableError,
)
from policyengine_simulation_entry.household_run_calculation_api_models import (
    HouseholdRunCalculationRequest,
    HouseholdRunCalculationsCreated,
    HouseholdRunCalculationState,
)
from policyengine_simulation_entry.household_run_calculations import (
    HouseholdRunCalculationService,
    ReportRunNotFoundError,
    household_run_calculations_for,
)
from policyengine_simulation_entry.simulation_database import SimulationDatabase
from policyengine_simulation_persistence import (
    EconomyRecordOutcomeUnknownError,
    EconomyRecordReferenceError,
    FoundHouseholdRunCalculation,
    NewHouseholdRunCalculation,
    ReportDefinition,
    ReportRunStatus,
    ReportWithRun,
    RunVersions,
    SideDefinition,
    SideRun,
    SimulationChoice,
    SimulationStatus,
    StoredReportRun,
)
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

REPORT_ID = UUID("00000000-0000-4000-8000-0000000000f0")
REPORT_RUN_ID = UUID("00000000-0000-4000-8000-0000000000f1")
BASELINE_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000f2")
BASELINE_RUN_ID = UUID("00000000-0000-4000-8000-0000000000f3")
REFORM_SIMULATION_ID = UUID("00000000-0000-4000-8000-0000000000f4")
REFORM_RUN_ID = UUID("00000000-0000-4000-8000-0000000000f5")
JOINED_CALCULATION_ID = UUID("00000000-0000-4000-8000-0000000000f6")
# The service's IDs, in the order it takes them: each side's proposed row.
BASELINE_CALCULATION_ID, REFORM_CALCULATION_ID = (UUID(int=1), UUID(int=2))
CONTEXT = {"observability_id": "observed"}
DATABASE_ERROR = OperationalError("SELECT 1", {}, Exception("server closed"))
LISTED = ["marginal_tax_rate", "household_net_income"]
RECORDED = ("household_net_income", "marginal_tax_rate")
AXES = [[{"name": "employment_income", "count": 3, "min": 0, "max": 60_000}]]
WORKER = manifest_household_worker("us")
CURRENT_VERSIONS = RunVersions(
    country_package_version=WORKER.bundle.country_package_version,
    policyengine_version=WORKER.bundle.policyengine_version,
)
STORED_REPORT = ReportDefinition(
    id=REPORT_ID,
    country="us",
    kind="household",
    year=2025,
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
STORED_RUN = StoredReportRun(
    id=REPORT_RUN_ID,
    report_id=REPORT_ID,
    status=ReportRunStatus.SUCCEEDED,
    versions=CURRENT_VERSIONS,
    baseline=SideRun(
        simulation_id=BASELINE_SIMULATION_ID, simulation_run_id=BASELINE_RUN_ID
    ),
    reform=SideRun(simulation_id=REFORM_SIMULATION_ID, simulation_run_id=REFORM_RUN_ID),
)


@dataclass
class FakeCalculationStore(FakeHouseholdReportStore):
    """Reads the report and run it is given; finds ``joined`` rows by run.

    Every other proposed row is inserted pending. ``create_failure`` is
    raised by the find-or-create instead of recording it.
    """

    definition: ReportDefinition | None = STORED_REPORT
    run: StoredReportRun | None = STORED_RUN
    report_read_failure: Exception | None = None
    joined: dict[UUID, FoundHouseholdRunCalculation] = field(default_factory=dict)
    proposals: list[list[NewHouseholdRunCalculation]] = field(default_factory=list)
    recorded_calculation_calls: list[tuple[UUID, str]] = field(default_factory=list)
    failed_calculations: list[tuple[UUID, str]] = field(default_factory=list)

    def read_report_with_run(
        self, report_id: UUID, report_run_id: UUID
    ) -> ReportWithRun:
        if self.report_read_failure is not None:
            raise self.report_read_failure
        definition = self.definition
        if definition is None or definition.id != report_id:
            return ReportWithRun(definition=None, run=None)
        run = self.run
        if run is None or run.id != report_run_id or run.report_id != report_id:
            run = None
        return ReportWithRun(definition=definition, run=run)

    def find_or_create_calculations(
        self, proposed: list[NewHouseholdRunCalculation]
    ) -> dict[UUID, FoundHouseholdRunCalculation]:
        if self.create_failure is not None:
            raise self.create_failure
        self.proposals.append(list(proposed))
        return {
            calculation.simulation_run_id: self.joined.get(
                calculation.simulation_run_id,
                FoundHouseholdRunCalculation(
                    id=calculation.id,
                    simulation_run_id=calculation.simulation_run_id,
                    inserted=True,
                    status=SimulationStatus.PENDING,
                ),
            )
            for calculation in proposed
        }

    def record_calculation_call(
        self, household_run_calculation_id: UUID, modal_call_id: str
    ) -> SimulationStatus | None:
        self.recorded_calculation_calls.append(
            (household_run_calculation_id, modal_call_id)
        )
        return SimulationStatus.PENDING

    def fail_unstarted_calculation(
        self, household_run_calculation_id: UUID, error_message: str
    ) -> bool:
        self.failed_calculations.append((household_run_calculation_id, error_message))
        return True


@dataclass
class FakeCalculationCaller:
    """Starts calls by recording them; ``failure`` is raised instead when set."""

    failure: Exception | None = None
    calls: list[tuple[Any, dict, UUID, Any]] = field(default_factory=list)

    async def start_household_run_calculation(
        self,
        worker,
        payload: dict[str, Any],
        *,
        household_run_calculation_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        if self.failure is not None:
            raise self.failure
        self.calls.append(
            (worker, payload, household_run_calculation_id, observability_context)
        )
        return f"fc-extra-{len(self.calls)}"


def _service(
    store: FakeCalculationStore,
    caller: FakeCalculationCaller | None = None,
    workers: FakeHouseholdWorkers | None = None,
) -> HouseholdRunCalculationService:
    return HouseholdRunCalculationService(
        store=store,
        workers=workers or FakeHouseholdWorkers(),
        caller=caller or FakeCalculationCaller(),
        call_start_timeout_seconds=0.05,
        new_id=numbered_ids(),
    )


def _create(
    service: HouseholdRunCalculationService,
    request: HouseholdRunCalculationRequest | None = None,
    *,
    report_run_id: UUID = REPORT_RUN_ID,
) -> HouseholdRunCalculationsCreated:
    return asyncio.run(
        service.create_calculations(
            REPORT_ID,
            report_run_id,
            request
            or HouseholdRunCalculationRequest.model_validate(
                {"variables": LISTED, "axes": AXES}
            ),
            observability_context=CONTEXT,
        )
    )


def _side_payload(calculation_id: UUID, parameters: dict) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "calculation_id": str(calculation_id),
        "country": "us",
        "year": "2025",
        "household": {**SITUATION, "axes": AXES},
        "policy": {"parameters": parameters},
        "add_missing_variables": False,
        "variables": list(RECORDED),
        "spm_selection_source": "request",
        "bundle": WORKER.bundle.model_dump(mode="json"),
    }


def _state(
    calculation_id: UUID,
    run_id: UUID,
    status: SimulationStatus = SimulationStatus.PENDING,
) -> HouseholdRunCalculationState:
    return HouseholdRunCalculationState(
        household_run_calculation_id=calculation_id,
        simulation_run_id=run_id,
        status=status,
    )


def test_each_sides_run_gets_an_extra_calculation_and_its_call() -> None:
    store = FakeCalculationStore()
    caller = FakeCalculationCaller()

    created = _create(_service(store, caller))

    assert store.reads == [
        {
            "country": "us",
            "household_id": HOUSEHOLD_ID,
            "choices": {
                "baseline": SimulationChoice(policy_id=None, dynamic_id=None),
                "reform": SimulationChoice(policy_id=POLICY_ID, dynamic_id=None),
            },
            "policyengine_version": WORKER.bundle.policyengine_version,
        }
    ]
    assert store.proposals == [
        [
            NewHouseholdRunCalculation(
                id=BASELINE_CALCULATION_ID,
                simulation_run_id=BASELINE_RUN_ID,
                simulation_id=BASELINE_SIMULATION_ID,
                variables=RECORDED,
                axes=AXES,
            ),
            NewHouseholdRunCalculation(
                id=REFORM_CALCULATION_ID,
                simulation_run_id=REFORM_RUN_ID,
                simulation_id=REFORM_SIMULATION_ID,
                variables=RECORDED,
                axes=AXES,
            ),
        ]
    ]
    assert caller.calls == [
        (
            WORKER,
            _side_payload(BASELINE_CALCULATION_ID, {}),
            BASELINE_CALCULATION_ID,
            CONTEXT,
        ),
        (
            WORKER,
            _side_payload(REFORM_CALCULATION_ID, REFORM),
            REFORM_CALCULATION_ID,
            CONTEXT,
        ),
    ]
    for _, payload, _, _ in caller.calls:
        HouseholdExecutionRequest.model_validate(payload)
    assert store.recorded_calculation_calls == [
        (BASELINE_CALCULATION_ID, "fc-extra-1"),
        (REFORM_CALCULATION_ID, "fc-extra-2"),
    ]
    assert created == HouseholdRunCalculationsCreated(
        report_id=REPORT_ID,
        report_run_id=REPORT_RUN_ID,
        baseline=_state(BASELINE_CALCULATION_ID, BASELINE_RUN_ID),
        reform=_state(REFORM_CALCULATION_ID, REFORM_RUN_ID),
    )


def test_a_calculation_without_axes_calculates_the_household_as_stored() -> None:
    store = FakeCalculationStore()
    caller = FakeCalculationCaller()

    _create(
        _service(store, caller),
        HouseholdRunCalculationRequest.model_validate({"variables": LISTED}),
    )

    assert [proposed.axes for proposed in store.proposals[0]] == [None, None]
    for _, payload, _, _ in caller.calls:
        assert payload["household"] == SITUATION


def test_a_joined_calculation_is_answered_as_it_is_and_gets_no_call() -> None:
    joined = FoundHouseholdRunCalculation(
        id=JOINED_CALCULATION_ID,
        simulation_run_id=BASELINE_RUN_ID,
        inserted=False,
        status=SimulationStatus.RUNNING,
    )
    store = FakeCalculationStore(joined={BASELINE_RUN_ID: joined})
    caller = FakeCalculationCaller()

    created = _create(_service(store, caller))

    assert [call[2] for call in caller.calls] == [REFORM_CALCULATION_ID]
    assert created.baseline == _state(
        JOINED_CALCULATION_ID, BASELINE_RUN_ID, SimulationStatus.RUNNING
    )
    assert created.reform == _state(REFORM_CALCULATION_ID, REFORM_RUN_ID)


def test_a_policy_compared_with_itself_names_one_calculation_on_both_sides() -> None:
    """Both sides name one simulation run, so one row and one call serve both."""
    store = FakeCalculationStore(
        definition=replace(STORED_REPORT, reform=STORED_REPORT.baseline),
        run=replace(STORED_RUN, reform=STORED_RUN.baseline),
    )
    caller = FakeCalculationCaller()

    created = _create(_service(store, caller))

    ((proposed,),) = store.proposals
    assert proposed.simulation_run_id == BASELINE_RUN_ID
    assert len(caller.calls) == 1
    assert (
        created.baseline
        == created.reform
        == _state(BASELINE_CALCULATION_ID, BASELINE_RUN_ID)
    )


def test_a_report_of_the_baseline_alone_has_no_reform_calculation() -> None:
    store = FakeCalculationStore(
        definition=replace(STORED_REPORT, reform=None),
        run=replace(STORED_RUN, reform=None),
    )
    caller = FakeCalculationCaller()

    created = _create(_service(store, caller))

    assert [proposed.simulation_run_id for proposed in store.proposals[0]] == [
        BASELINE_RUN_ID
    ]
    assert created.reform is None


def test_an_unknown_report_or_run_is_refused_before_anything_is_written() -> None:
    unknown_report = FakeCalculationStore(definition=None)
    unknown_run = FakeCalculationStore(run=None)

    with pytest.raises(EconomyRecordNotFoundError) as no_report:
        _create(_service(unknown_report))
    with pytest.raises(ReportRunNotFoundError):
        _create(_service(unknown_run))

    assert no_report.value.record == "report"
    for store in (unknown_report, unknown_run):
        assert (store.reads, store.proposals) == ([], [])


@pytest.mark.parametrize("kind", ["economy", "budget_window"])
def test_a_report_without_households_has_no_extra_calculations(kind) -> None:
    store = FakeCalculationStore(definition=replace(STORED_REPORT, kind=kind))

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _create(_service(store))

    assert refused.value.code == "household_calculations_not_available"
    ((reason,),) = (refused.value.reasons,)
    assert reason.loc == ("path", "report_id")
    assert (store.reads, store.proposals) == ([], [])


def test_a_run_on_other_versions_than_the_default_workers_is_refused() -> None:
    """Its extra calculations would not match it: the report is re-run first."""
    older = RunVersions(country_package_version="1.0.0", policyengine_version="6.0.0")
    store = FakeCalculationStore(run=replace(STORED_RUN, versions=older))
    caller = FakeCalculationCaller()

    with pytest.raises(EconomyRerunConflictError) as refused:
        _create(_service(store, caller))

    assert refused.value.code == "report_run_not_current"
    assert (store.proposals, caller.calls) == ([], [])


def test_a_failed_run_is_refused_until_the_report_is_re_run() -> None:
    """Anthony's answer to D2 · 3c's decision 3: a failed run has no extras."""
    store = FakeCalculationStore(run=replace(STORED_RUN, status=ReportRunStatus.FAILED))
    caller = FakeCalculationCaller()

    with pytest.raises(EconomyRerunConflictError) as refused:
        _create(_service(store, caller))

    assert refused.value.code == "report_run_failed"
    assert (store.reads, store.proposals, caller.calls) == ([], [], [])


@pytest.mark.parametrize(
    "status",
    [ReportRunStatus.PENDING, ReportRunStatus.RUNNING, ReportRunStatus.SUCCEEDED],
)
def test_an_unfailed_run_gets_extra_calculations(status) -> None:
    store = FakeCalculationStore(run=replace(STORED_RUN, status=status))

    created = _create(_service(store))

    assert created.baseline == _state(BASELINE_CALCULATION_ID, BASELINE_RUN_ID)


def test_a_stored_household_the_contract_cannot_read_is_located_at_the_report() -> None:
    store = FakeCalculationStore(document={"people": "not a list of people"})

    with pytest.raises(EconomySubmissionUnprocessableError) as refused:
        _create(_service(store))

    assert refused.value.code == "household_not_calculable"
    assert [reason.loc for reason in refused.value.reasons] == [
        ("report", "household_id")
    ]
    assert store.proposals == []


def test_an_unreadable_database_answers_503() -> None:
    store = FakeCalculationStore(report_read_failure=DATABASE_ERROR)

    with pytest.raises(EconomySubmissionUnavailableError) as unavailable:
        _create(_service(store))

    assert unavailable.value.code == "database_unavailable"


def test_a_run_deleted_after_its_read_is_answered_as_unknown() -> None:
    store = FakeCalculationStore(
        create_failure=EconomyRecordReferenceError(
            "household_run_calculations", "simulation_run_id"
        )
    )

    with pytest.raises(ReportRunNotFoundError):
        _create(_service(store))


def test_a_calculation_modal_refuses_is_failed_and_answered_failed() -> None:
    """The next identical request then inserts another, as for cliffs."""
    store = FakeCalculationStore()
    caller = FakeCalculationCaller(failure=ConnectionError("Modal is down"))

    created = _create(_service(store, caller))

    assert [failed_id for failed_id, _ in store.failed_calculations] == [
        BASELINE_CALCULATION_ID,
        REFORM_CALCULATION_ID,
    ]
    for _, message in store.failed_calculations:
        assert message.startswith("modal_call_refused:")
    assert store.recorded_calculation_calls == []
    assert created.baseline.status == SimulationStatus.FAILED
    assert created.reform is not None
    assert created.reform.status == SimulationStatus.FAILED


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"variables": []},
        {"variables": ["age", "age"]},
        {"variables": ["age\x00"]},
        {"variables": ["age"], "add_missing_variables": True},
        {
            "variables": ["age"],
            "axes": [[{"name": "employment_income", "count": 0, "min": 0, "max": 1}]],
        },
    ],
    ids=["no-list", "empty", "repeated", "nul", "unknown-field", "no-points"],
)
def test_a_malformed_extra_calculation_is_refused(body) -> None:
    with pytest.raises(ValidationError):
        HouseholdRunCalculationRequest.model_validate(body)


@dataclass
class FakeCalculations:
    """Records each route call, and answers as told."""

    failure: Exception | None = None
    created: list[tuple[UUID, UUID, HouseholdRunCalculationRequest]] = field(
        default_factory=list
    )

    async def create_calculations(
        self,
        report_id: UUID,
        report_run_id: UUID,
        request: HouseholdRunCalculationRequest,
        *,
        observability_context: dict[str, Any] | None,
    ) -> HouseholdRunCalculationsCreated:
        self.created.append((report_id, report_run_id, request))
        if self.failure is not None:
            raise self.failure
        return HouseholdRunCalculationsCreated(
            report_id=report_id,
            report_run_id=report_run_id,
            baseline=_state(BASELINE_CALCULATION_ID, BASELINE_RUN_ID),
            reform=None,
        )


def _client(
    monkeypatch,
    calculations: FakeCalculations | HouseholdRunCalculationService | None,
) -> TestClient:
    monkeypatch.setattr(
        app_module,
        "household_run_calculations_for",
        lambda settings, database: calculations,
    )
    return TestClient(
        create_app(
            settings=make_settings(),
            backend=FakeBackend(),
            auth_dependency=lambda: None,
        )
    )


PATH = f"/reports/{REPORT_ID}/runs/{REPORT_RUN_ID}/household-calculations"


def test_the_route_answers_201_with_each_sides_calculation(monkeypatch) -> None:
    calculations = FakeCalculations()

    with _client(monkeypatch, calculations) as client:
        result = client.post(PATH, json={"variables": LISTED, "axes": AXES})

    assert result.status_code == 201
    assert result.json() == {
        "report_id": str(REPORT_ID),
        "report_run_id": str(REPORT_RUN_ID),
        "baseline": {
            "household_run_calculation_id": str(BASELINE_CALCULATION_ID),
            "simulation_run_id": str(BASELINE_RUN_ID),
            "status": "pending",
        },
        "reform": None,
    }
    ((report_id, report_run_id, request),) = calculations.created
    assert (report_id, report_run_id) == (REPORT_ID, REPORT_RUN_ID)
    assert request.variables == tuple(LISTED)


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (EconomyRecordNotFoundError("report"), "unknown_report"),
        (ReportRunNotFoundError(REPORT_RUN_ID), "unknown_report_run"),
    ],
)
def test_the_route_answers_404_for_an_unknown_report_or_run(
    monkeypatch, failure, code
) -> None:
    with _client(monkeypatch, FakeCalculations(failure=failure)) as client:
        result = client.post(PATH, json={"variables": LISTED})

    assert result.status_code == 404
    assert result.json()["code"] == code


def test_the_route_answers_an_unconfirmed_commit_as_possibly_written(
    monkeypatch, caplog
) -> None:
    """As other creates answer it: a 500 that may follow a write, never a 503."""
    commit_failed = EconomyRecordOutcomeUnknownError("the commit failed")
    commit_failed.__cause__ = DATABASE_ERROR
    caller = FakeCalculationCaller()
    service = _service(FakeCalculationStore(create_failure=commit_failed), caller)

    with _client(monkeypatch, service) as client:
        result = client.post(PATH, json={"variables": LISTED})

    assert result.status_code == 500
    assert result.json() == {
        "code": "internal_error",
        "detail": (
            "The service may have created the report run's extra calculations, "
            "but could not confirm they were written. An identical request "
            "finds them."
        ),
    }
    (logged,) = [
        record
        for record in caplog.records
        if record.getMessage() == "household_run_calculations_outcome_unknown"
    ]
    assert logged.__dict__["error_type"] == "OperationalError"
    assert caller.calls == []


def test_the_route_answers_409_for_a_run_on_other_versions(monkeypatch) -> None:
    failure = EconomyRerunConflictError(
        code="report_run_not_current", detail="Re-run the report first."
    )
    with _client(monkeypatch, FakeCalculations(failure=failure)) as client:
        result = client.post(PATH, json={"variables": LISTED})

    assert result.status_code == 409
    assert result.json()["code"] == "report_run_not_current"


def test_the_route_answers_503_when_extra_calculations_are_not_configured(
    monkeypatch,
) -> None:
    with _client(monkeypatch, None) as client:
        result = client.post(PATH, json={"variables": LISTED})

    assert result.status_code == 503
    assert result.json()["code"] == "not_configured"
    assert "Retry-After" in result.headers


def test_the_route_refuses_a_malformed_body_before_calling_the_service(
    monkeypatch,
) -> None:
    calculations = FakeCalculations()

    with _client(monkeypatch, calculations) as client:
        result = client.post(PATH, json={"variables": []})

    assert result.status_code == 422
    assert calculations.created == []


DATABASE_URL = "postgresql://simulation_service:secret@db.example:5432/postgres"


def test_extra_calculations_are_built_only_when_households_are_configured() -> None:
    """Nothing reaches the database or Modal until the first request."""
    database = SimulationDatabase.from_url(DATABASE_URL)
    try:
        configured = household_run_calculations_for(
            make_settings(
                simulation_database_url=DATABASE_URL, v2_modal_environment="staging"
            ),
            database,
        )
        unconfigured = household_run_calculations_for(make_settings(), database)
    finally:
        database.dispose()

    assert isinstance(configured, HouseholdRunCalculationService)
    assert unconfigured is None
    assert household_run_calculations_for(make_settings(), None) is None
