"""Submitting and reading household calculations, with the database and Modal faked.

The store's own reads and writes are tested against PostgreSQL in the
persistence library; here a fake store records what the service asks of it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
from household_fixtures import NO_VERSIONS, household_worker_version
from policyengine_simulation_contract.household_execution import (
    MAXIMUM_PEOPLE,
    HouseholdExecutionRequest,
)
from policyengine_simulation_contract.stage12_manifest import V2VersionManifest
from policyengine_simulation_entry.household_api_models import (
    HouseholdCalculationAccepted,
    HouseholdCalculationRequest,
    InlineHouseholdCalculationRequest,
)
from policyengine_simulation_entry.household_calculations import (
    HouseholdCalculationInternalError,
    HouseholdCalculationOutcomeUnknownError,
    HouseholdCalculationRefusedError,
    HouseholdCalculationService,
    HouseholdCalculationUnavailableError,
    HouseholdCalculationUnprocessableError,
    UnprocessableReason,
    prepare_household_job,
)
from policyengine_simulation_entry.household_workers import (
    HouseholdFunctionUnavailableError,
    HouseholdWorker,
    VersionManifestUnavailableError,
    household_worker,
)
from policyengine_simulation_persistence import (
    DynamicWithoutValuesError,
    EconomyRecordOutcomeUnknownError,
    HouseholdCalculationInputs,
    HouseholdJobRecord,
    HouseholdJobReferenceError,
    HouseholdJobStatus,
    MissingPolicyParametersError,
    NewHouseholdJob,
    OverlappingReformError,
    SimulationReform,
    StoredHousehold,
    UnknownCatalogVersionError,
    UnknownDynamicError,
    UnknownHouseholdError,
    UnknownPolicyError,
)
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

if TYPE_CHECKING:
    from collections.abc import Callable

    from policyengine_simulation_entry.requested_versions import RequestedVersions

JOB_ID = UUID("00000000-0000-4000-8000-0000000000aa")
HOUSEHOLD_ID = UUID("00000000-0000-4000-8000-0000000000bb")
POLICY_ID = UUID("00000000-0000-4000-8000-0000000000cc")
DYNAMIC_ID = UUID("00000000-0000-4000-8000-0000000000ce")
CATALOG_VERSION_ID = UUID("00000000-0000-4000-8000-0000000000dd")
CTC_AMOUNT = "gov.irs.credits.ctc.amount.base[0].amount"
REFORM = {CTC_AMOUNT: {"2026-01-01.2200-12-31": 3_000}}
ELASTICITY = "gov.simulation.labor_supply_responses.elasticities.income"
DYNAMIC_VALUES = {ELASTICITY: {"2026-01-01.2200-12-31": -0.05}}
STORED_DOCUMENT = {
    "people": [
        {
            "id": "you",
            "values": {"age": 40, "employment_income": {"2026": 30_000}},
            "memberships": {
                "household": "your household",
                "family": "your family",
                "tax_unit": "your tax unit",
                "spm_unit": "your spm unit",
                "marital_unit": "your marital unit",
            },
        }
    ],
    "household": [{"id": "your household", "values": {"household_net_income": None}}],
    "family": [{"id": "your family", "values": {}}],
    "tax_unit": [{"id": "your tax unit", "values": {}}],
    "spm_unit": [{"id": "your spm unit", "values": {}}],
    "marital_unit": [{"id": "your marital unit", "values": {}}],
}
SITUATION = {
    "people": {"you": {"age": 40, "employment_income": {"2026": 30_000}}},
    "households": {
        "your household": {"members": ["you"], "household_net_income": None}
    },
    "families": {"your family": {"members": ["you"]}},
    "tax_units": {"your tax unit": {"members": ["you"]}},
    "spm_units": {"your spm unit": {"members": ["you"]}},
    "marital_units": {"your marital unit": {"members": ["you"]}},
}
SAVED_SPM = {"scenario": "ce_trend", "geography_kind": "national"}
DATABASE_ERROR = OperationalError("SELECT 1", {}, Exception("server closed"))


def _manifest_worker(
    country: str, requested: RequestedVersions = NO_VERSIONS
) -> HouseholdWorker:
    """Return the country's household function in a manifest of one worker."""
    version = household_worker_version()
    manifest = V2VersionManifest(
        generation="test",
        default_version=version.bundle.policyengine_version,
        versions={version.bundle.policyengine_version: version},
    )
    return household_worker(manifest, country, requested)


def _expected_policy_fields(reform: dict[str, dict[str, object]]) -> dict[str, object]:
    """Return how the household contract's request names the job's one policy."""
    return {"policy": {"parameters": reform}}


class FakeWorkers:
    """The requested worker's household functions, or the lookup's failure."""

    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.countries: list[str] = []

    def worker(self, country: str, requested: RequestedVersions) -> HouseholdWorker:
        self.countries.append(country)
        if self.failure is not None:
            raise self.failure
        return _manifest_worker(country, requested)


@dataclass
class FakeStore:
    """Records what the service asks of the database, and answers as told."""

    default_year: int | None = 2026
    document: dict[str, Any] = field(default_factory=lambda: dict(STORED_DOCUMENT))
    reform: dict[str, dict[str, object]] = field(default_factory=dict)
    # The parameters among ``reform``'s that the dynamic sets.
    dynamic_parameters: frozenset[str] = frozenset()
    read_failure: Exception | None = None
    create_failure: Exception | None = None
    record_failure: Exception | None = None
    recorded_status: HouseholdJobStatus = HouseholdJobStatus.PENDING
    stored_job: HouseholdJobRecord | None = None
    # Set once the household function has claimed the job: a failure write
    # then changes nothing.
    claimed_by_function: bool = False
    fail_failure: Exception | None = None
    job_read_failure: Exception | None = None
    # Raised by the catalog version's read, which an inline household needs alone.
    catalog_failure: Exception | None = None
    catalog_reads: list[dict[str, Any]] = field(default_factory=list)
    reads: list[dict[str, Any]] = field(default_factory=list)
    created: list[NewHouseholdJob] = field(default_factory=list)
    recorded: list[tuple[UUID, str]] = field(default_factory=list)
    failed: list[tuple[UUID, str]] = field(default_factory=list)

    def read_inputs(self, **arguments: Any) -> HouseholdCalculationInputs:
        self.reads.append(arguments)
        if self.read_failure is not None:
            raise self.read_failure
        return HouseholdCalculationInputs(
            catalog_version_id=CATALOG_VERSION_ID,
            household=StoredHousehold(
                id=arguments["household_id"],
                country=arguments["country"],
                default_year=self.default_year,
                document=self.document,
            ),
            reform=SimulationReform(
                values=self.reform, dynamic_parameters=self.dynamic_parameters
            ),
        )

    def read_catalog_version(self, **arguments: Any) -> UUID:
        self.catalog_reads.append(arguments)
        if self.catalog_failure is not None:
            raise self.catalog_failure
        return CATALOG_VERSION_ID

    def create_job(self, job: NewHouseholdJob) -> None:
        if self.create_failure is not None:
            raise self.create_failure
        self.created.append(job)

    def record_call(self, job_id: UUID, modal_call_id: str) -> HouseholdJobStatus:
        if self.record_failure is not None:
            raise self.record_failure
        self.recorded.append((job_id, modal_call_id))
        return self.recorded_status

    def fail_unstarted(self, job_id: UUID, error_message: str) -> bool:
        self.failed.append((job_id, error_message))
        if self.fail_failure is not None:
            raise self.fail_failure
        return not self.claimed_by_function

    def claim_as_the_function(self, job_id: UUID) -> None:
        """Claim the job as the household function does, once Modal runs it."""
        self.claimed_by_function = True
        self.stored_job = _record(job_id, status=HouseholdJobStatus.RUNNING)

    def read(self, job_id: UUID) -> HouseholdJobRecord | None:
        if self.read_failure is not None:
            raise self.read_failure
        if self.job_read_failure is not None:
            raise self.job_read_failure
        return (
            self.stored_job
            if self.stored_job and self.stored_job.id == job_id
            else None
        )


@dataclass
class FakeCaller:
    """Records each household function call, and answers as Modal would."""

    failure: Exception | None = None
    delay_seconds: float = 0.0
    # Called once Modal has accepted the call, before it answers: the
    # household function may start then, and its answer may come too late.
    on_accepted: Callable[[UUID], None] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def spawn(
        self,
        worker: HouseholdWorker,
        payload: dict[str, Any],
        *,
        household_job_id: UUID,
        observability_context: dict[str, Any] | None,
    ) -> str:
        self.calls.append(
            {
                "worker": worker,
                "payload": payload,
                "household_job_id": household_job_id,
                "observability_context": observability_context,
            }
        )
        if self.on_accepted is not None:
            self.on_accepted(household_job_id)
        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)
        if self.failure is not None:
            raise self.failure
        return "fc-household-1"


def _service(
    store: FakeStore | None = None,
    workers: FakeWorkers | None = None,
    caller: FakeCaller | None = None,
    **options: Any,
) -> tuple[HouseholdCalculationService, FakeStore, FakeWorkers, FakeCaller]:
    store = store or FakeStore()
    workers = workers or FakeWorkers()
    caller = caller or FakeCaller()
    service = HouseholdCalculationService(
        store=store,
        workers=workers,
        caller=caller,
        new_job_id=lambda: JOB_ID,
        **options,
    )
    return service, store, workers, caller


def _request(**fields: Any) -> HouseholdCalculationRequest:
    return HouseholdCalculationRequest.model_validate(
        {"country": "us", "household_id": str(HOUSEHOLD_ID), **fields}
    )


@pytest.mark.asyncio
async def test_a_calculation_creates_its_job_then_starts_and_records_its_call():
    service, store, workers, caller = _service(FakeStore(reform=REFORM))
    context = {"observability_id": "00000000-0000-4000-8000-0000000000ee"}

    accepted = await service.submit(
        _request(policy_id=str(POLICY_ID), add_missing_variables=True),
        observability_context=context,
    )

    worker = _manifest_worker("us")
    assert (accepted.job_id, accepted.status) == (JOB_ID, HouseholdJobStatus.PENDING)
    assert workers.countries == ["us"]
    assert store.reads == [
        {
            "country": "us",
            "household_id": HOUSEHOLD_ID,
            "policy_id": POLICY_ID,
            "dynamic_id": None,
            "policyengine_version": "6.17.1",
        }
    ]
    assert store.created == [
        NewHouseholdJob(
            id=JOB_ID,
            country="us",
            household_id=HOUSEHOLD_ID,
            policy_id=POLICY_ID,
            dynamic_id=None,
            year=2026,
            request_data={
                "country": "us",
                "household_id": str(HOUSEHOLD_ID),
                "policy_id": str(POLICY_ID),
                "add_missing_variables": True,
            },
            tax_benefit_model_version_id=CATALOG_VERSION_ID,
            country_package_version="2.2.1",
            policyengine_version="6.17.1",
        )
    ]
    (call,) = caller.calls
    assert call["worker"] == worker
    assert call["household_job_id"] == JOB_ID
    assert call["observability_context"] == context
    assert call["payload"] == HouseholdExecutionRequest.model_validate(
        {
            "calculation_id": JOB_ID,
            "country": "us",
            "year": "2026",
            "household": SITUATION,
            **_expected_policy_fields(REFORM),
            "add_missing_variables": True,
            "bundle": worker.bundle,
        }
    ).model_dump(mode="json")
    assert "spm" not in call["payload"]
    assert store.recorded == [(JOB_ID, "fc-household-1")]
    assert store.failed == []


@pytest.mark.asyncio
async def test_a_dynamic_is_read_stored_and_applied_with_the_policy():
    # The store reads the policy's and the dynamic's values as one reform.
    service, store, _, caller = _service(
        FakeStore(
            reform={**REFORM, **DYNAMIC_VALUES},
            dynamic_parameters=frozenset(DYNAMIC_VALUES),
        )
    )

    await service.submit(
        _request(policy_id=str(POLICY_ID), dynamic_id=str(DYNAMIC_ID)),
        observability_context=None,
    )

    assert (store.reads[0]["policy_id"], store.reads[0]["dynamic_id"]) == (
        POLICY_ID,
        DYNAMIC_ID,
    )
    (job,) = store.created
    assert (job.policy_id, job.dynamic_id) == (POLICY_ID, DYNAMIC_ID)
    assert job.request_data["dynamic_id"] == str(DYNAMIC_ID)
    payload = caller.calls[0]["payload"]
    assert payload["policy"] == {"parameters": {**REFORM, **DYNAMIC_VALUES}}


@pytest.mark.asyncio
async def test_current_law_is_calculated_as_a_policy_without_parameters():
    service, store, _, caller = _service()

    await service.submit(_request(), observability_context=None)

    assert store.reads[0]["policy_id"] is None
    assert store.reads[0]["dynamic_id"] is None
    assert store.created[0].policy_id is None
    assert store.created[0].dynamic_id is None
    payload = caller.calls[0]["payload"]
    assert {
        name: payload[name] for name in _expected_policy_fields({})
    } == _expected_policy_fields({})
    assert caller.calls[0]["payload"]["add_missing_variables"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_fields", "saved", "expected_spm", "expected_source"),
    [
        # The request's settings are its choice.
        (
            {"spm": {"scenario": "zero_real"}},
            SAVED_SPM,
            {"scenario": "zero_real"},
            "request",
        ),
        # Otherwise the household's saved selection is used, as saved.
        ({}, SAVED_SPM, SAVED_SPM, "saved_household"),
    ],
)
async def test_the_spm_settings_come_from_the_request_or_the_saved_household(
    request_fields, saved, expected_spm, expected_source
):
    service, _, _, caller = _service(
        FakeStore(document={**STORED_DOCUMENT, "spm": saved})
    )

    await service.submit(_request(**request_fields), observability_context=None)

    payload = caller.calls[0]["payload"]
    assert payload["spm"] == expected_spm
    assert payload["spm_selection_source"] == expected_source


def test_an_explicit_null_spm_selection_is_refused():
    """Omit ``spm`` to send no settings; null is no selection."""
    with pytest.raises(ValidationError, match="spm"):
        _request(spm=None)


@pytest.mark.asyncio
async def test_axes_are_calculated_with_the_stored_household():
    """The request's axes vary the stored household's inputs across points."""
    axes = [[{"name": "employment_income", "count": 5, "min": 0, "max": 80_000}]]
    service, store, _, caller = _service()

    await service.submit(_request(axes=axes), observability_context=None)

    assert caller.calls[0]["payload"]["household"] == {**SITUATION, "axes": axes}
    assert store.created[0].request_data["axes"] == axes


@pytest.mark.asyncio
async def test_without_axes_the_household_has_none():
    service, store, _, caller = _service()

    await service.submit(_request(), observability_context=None)

    assert "axes" not in caller.calls[0]["payload"]["household"]
    assert "axes" not in store.created[0].request_data


LISTED_VARIABLES = ["household_net_income", "employment_income"]


@pytest.mark.asyncio
async def test_a_stored_households_listed_variables_reach_its_function_and_job():
    """The household function calculates them; the job keeps them as sent."""
    service, store, _, caller = _service()

    await service.submit(
        _request(variables=LISTED_VARIABLES), observability_context=None
    )

    payload = caller.calls[0]["payload"]
    assert payload["variables"] == LISTED_VARIABLES
    assert payload["add_missing_variables"] is False
    assert store.created[0].request_data["variables"] == LISTED_VARIABLES


@pytest.mark.parametrize(
    "axes",
    [
        # Parallel axes must share one point count.
        [
            [
                {"name": "employment_income", "count": 5, "min": 0, "max": 1},
                {"name": "age", "count": 4, "min": 0, "max": 1},
            ]
        ],
        # At most 10,000 points in all.
        [
            [{"name": "employment_income", "count": 101, "min": 0, "max": 1}],
            [{"name": "age", "count": 100, "min": 0, "max": 1}],
        ],
        # At most eight groups.
        [
            [{"name": f"variable_{group}", "count": 1, "min": 0, "max": 1}]
            for group in range(9)
        ],
    ],
)
def test_axes_beyond_the_household_contracts_limits_are_refused(axes):
    with pytest.raises(ValidationError):
        _request(axes=axes)


@pytest.mark.asyncio
async def test_without_spm_settings_or_a_saved_selection_none_is_sent():
    """The household function then inherits the bundle's certified defaults."""
    service, _, _, caller = _service(
        FakeStore(document={**STORED_DOCUMENT, "spm": None})
    )

    await service.submit(_request(), observability_context=None)

    assert "spm" not in caller.calls[0]["payload"]
    assert caller.calls[0]["payload"]["spm_selection_source"] == "request"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "workers", "code", "detail"),
    [
        (
            FakeStore(),
            FakeWorkers(
                HouseholdFunctionUnavailableError(
                    "the v2 worker for .py 6.17.1 has no household function for us"
                )
            ),
            "no_household_function",
            "the v2 worker for .py 6.17.1 has no household function for us",
        ),
        (
            FakeStore(
                read_failure=UnknownCatalogVersionError(
                    "us has no catalog version for .py 6.17.1"
                )
            ),
            FakeWorkers(),
            "unknown_catalog_version",
            "us has no catalog version for .py 6.17.1, the v2 worker's version",
        ),
        (
            FakeStore(read_failure=UnknownHouseholdError("us has no household x")),
            FakeWorkers(),
            "unknown_household",
            "us has no household x",
        ),
        (
            FakeStore(read_failure=UnknownPolicyError("us has no policy y")),
            FakeWorkers(),
            "unknown_policy",
            "us has no policy y",
        ),
        # A dynamic of another country is refused as a missing one.
        (
            FakeStore(read_failure=UnknownDynamicError("us has no dynamic z")),
            FakeWorkers(),
            "unknown_dynamic",
            "us has no dynamic z",
        ),
        # A dynamic whose values this release can't read is the service's state.
        (
            FakeStore(
                read_failure=DynamicWithoutValuesError(
                    "us's dynamic z has no parameter values the service can read"
                )
            ),
            FakeWorkers(),
            "dynamic_without_values",
            "us's dynamic z has no parameter values the service can read",
        ),
    ],
)
async def test_a_missing_row_or_function_is_refused_before_anything_is_written(
    store, workers, code, detail
):
    service, store, _, caller = _service(store, workers)

    with pytest.raises(HouseholdCalculationRefusedError) as raised:
        await service.submit(_request(), observability_context=None)

    assert (raised.value.code, raised.value.detail) == (code, detail)
    assert store.created == []
    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "reasons"),
    [
        (
            FakeStore(default_year=None),
            [
                (
                    ("body", "household_id"),
                    "the household has no default year to calculate",
                    "household_without_default_year",
                )
            ],
        ),
        (
            FakeStore(document={"people": [{"id": "you"}]}),
            [
                (
                    ("body", "household_id"),
                    "the stored household's people or groups cannot be read: "
                    "KeyError('values')",
                    "household_unreadable",
                )
            ],
        ),
        (
            FakeStore(
                read_failure=MissingPolicyParametersError([CTC_AMOUNT, "gov.removed"])
            ),
            [
                (
                    ("body", "policy_id", name),
                    "the catalog version for .py 6.17.1 has no such parameter",
                    "missing_parameter",
                )
                for name in (CTC_AMOUNT, "gov.removed")
            ],
        ),
        (
            FakeStore(
                read_failure=MissingPolicyParametersError(
                    ["gov.simulation.removed"], source="dynamic"
                )
            ),
            [
                (
                    ("body", "dynamic_id", "gov.simulation.removed"),
                    "the catalog version for .py 6.17.1 has no such parameter",
                    "missing_parameter",
                )
            ],
        ),
        (
            FakeStore(read_failure=OverlappingReformError([ELASTICITY])),
            [
                (
                    ("body", "dynamic_id", ELASTICITY),
                    "the policy and the dynamic both set this parameter",
                    "overlapping_parameter",
                )
            ],
        ),
    ],
)
async def test_stored_data_that_cannot_be_calculated_is_unprocessable(store, reasons):
    service, store, _, caller = _service(store)

    with pytest.raises(HouseholdCalculationUnprocessableError) as raised:
        await service.submit(
            _request(policy_id=str(POLICY_ID)), observability_context=None
        )

    assert [
        (reason.loc, reason.msg, reason.type) for reason in raised.value.reasons
    ] == reasons
    assert store.created == []
    assert caller.calls == []


@pytest.mark.asyncio
async def test_what_the_household_contract_refuses_is_named_by_its_field():
    """A group no one belongs to and a policy value that is an object."""
    document = {
        **STORED_DOCUMENT,
        "family": [*STORED_DOCUMENT["family"], {"id": "nobody's family", "values": {}}],
    }
    service, store, _, caller = _service(
        FakeStore(
            document=document, reform={CTC_AMOUNT: {"2026-01-01.2200-12-31": {"a": 1}}}
        )
    )

    with pytest.raises(HouseholdCalculationUnprocessableError) as raised:
        await service.submit(
            _request(policy_id=str(POLICY_ID)), observability_context=None
        )

    locations = [reason.loc for reason in raised.value.reasons]
    assert (
        "body",
        "household_id",
        "household",
        "families",
        "nobody's family",
        "members",
    ) in locations
    assert any(
        location[:3] == ("body", "policy_id", "policy") for location in locations
    )
    assert store.created == []
    assert caller.calls == []


@pytest.mark.asyncio
async def test_a_dynamics_value_the_contract_refuses_is_named_by_its_field():
    refused_value = {"2026-01-01.2200-12-31": {"not": "a value"}}
    service, _, _, caller = _service(
        FakeStore(
            reform={CTC_AMOUNT: refused_value, ELASTICITY: refused_value},
            dynamic_parameters=frozenset({ELASTICITY}),
        )
    )

    with pytest.raises(HouseholdCalculationUnprocessableError) as raised:
        await service.submit(
            _request(policy_id=str(POLICY_ID), dynamic_id=str(DYNAMIC_ID)),
            observability_context=None,
        )

    fields = {reason.loc[:5] for reason in raised.value.reasons}
    assert fields == {
        ("body", "policy_id", "policy", "parameters", CTC_AMOUNT),
        ("body", "dynamic_id", "policy", "parameters", ELASTICITY),
    }
    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "workers", "code"),
    [
        (
            FakeStore(),
            FakeWorkers(VersionManifestUnavailableError("x")),
            "manifest_unavailable",
        ),
        (FakeStore(read_failure=DATABASE_ERROR), FakeWorkers(), "database_unavailable"),
        (
            FakeStore(create_failure=DATABASE_ERROR),
            FakeWorkers(),
            "database_unavailable",
        ),
    ],
)
async def test_an_unreadable_manifest_or_database_starts_nothing(store, workers, code):
    service, store, _, caller = _service(store, workers)

    with pytest.raises(HouseholdCalculationUnavailableError) as raised:
        await service.submit(_request(), observability_context=None)

    assert raised.value.code == code
    assert raised.value.household_job_id is None
    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("column_name", "detail"),
    [
        ("household_id", f"the household {HOUSEHOLD_ID} no longer exists"),
        ("policy_id", f"the policy {POLICY_ID} no longer exists"),
        (
            "tax_benefit_model_version_id",
            f"the catalog version {CATALOG_VERSION_ID} no longer exists",
        ),
        (None, "a row the household job names no longer exists"),
    ],
)
async def test_a_row_deleted_before_the_job_is_created_is_named(column_name, detail):
    """The database's foreign keys refuse the job, with SQLSTATE 23503."""
    service, _, _, caller = _service(
        FakeStore(create_failure=HouseholdJobReferenceError(column_name))
    )

    with pytest.raises(HouseholdCalculationRefusedError) as raised:
        await service.submit(
            _request(policy_id=str(POLICY_ID)), observability_context=None
        )

    assert (raised.value.code, raised.value.detail) == ("missing_reference", detail)
    assert caller.calls == []


@pytest.mark.asyncio
async def test_a_dynamic_deleted_before_the_job_is_created_is_named():
    service, _, _, caller = _service(
        FakeStore(create_failure=HouseholdJobReferenceError("dynamic_id"))
    )

    with pytest.raises(HouseholdCalculationRefusedError) as raised:
        await service.submit(
            _request(dynamic_id=str(DYNAMIC_ID)), observability_context=None
        )

    assert (raised.value.code, raised.value.detail) == (
        "missing_reference",
        f"the dynamic {DYNAMIC_ID} no longer exists",
    )
    assert caller.calls == []


@pytest.mark.asyncio
async def test_a_job_whose_commit_is_unconfirmed_may_exist_and_starts_no_call(
    caplog,
):
    """The commit may have been applied, so no 503 may say nothing was created."""
    lost_commit = EconomyRecordOutcomeUnknownError("the commit failed")
    lost_commit.__cause__ = DATABASE_ERROR
    service, _, _, caller = _service(FakeStore(create_failure=lost_commit))

    with pytest.raises(HouseholdCalculationOutcomeUnknownError) as raised:
        await service.submit(_request(), observability_context=None)

    assert raised.value.error_type == "OperationalError"
    assert caller.calls == []
    # The route logs the outcome, once; the service logs no failed create.
    assert "household_job_not_created" not in caplog.messages


@pytest.mark.asyncio
async def test_a_job_whose_insert_fails_is_logged_by_the_service(caplog):
    """The service logs a create that wrote nothing, unlike an unconfirmed one.

    The test above relies on this event to show that the service logs no
    unconfirmed commit.
    """
    service, _, _, _ = _service(FakeStore(create_failure=DATABASE_ERROR))

    with pytest.raises(HouseholdCalculationUnavailableError):
        await service.submit(_request(), observability_context=None)

    assert caplog.messages.count("household_job_not_created") == 1


@pytest.mark.asyncio
async def test_a_call_modal_refuses_fails_its_job_at_once():
    service, store, _, _ = _service(
        caller=FakeCaller(failure=ConnectionError("Modal is unreachable"))
    )

    with pytest.raises(HouseholdCalculationUnavailableError) as raised:
        await service.submit(_request(), observability_context=None)

    assert raised.value.code == "modal_call_refused"
    assert raised.value.household_job_id == JOB_ID
    assert store.failed == [
        (
            JOB_ID,
            "Modal did not accept the household function's call (ConnectionError).",
        )
    ]
    assert store.recorded == []


@pytest.mark.asyncio
async def test_a_call_modal_does_not_accept_in_time_fails_its_job():
    service, store, _, _ = _service(
        caller=FakeCaller(delay_seconds=1.0), call_start_timeout_seconds=0.01
    )

    with pytest.raises(HouseholdCalculationUnavailableError) as raised:
        await service.submit(_request(), observability_context=None)

    assert raised.value.code == "modal_call_refused"
    assert store.failed == [
        (
            JOB_ID,
            "Modal did not accept the household function's call (TimeoutError).",
        )
    ]


@pytest.mark.asyncio
async def test_a_call_accepted_after_the_wait_runs_and_is_answered_as_it_stands():
    """Modal accepted the call late, and the function claimed the job first.

    The failure write then changes nothing, so the job is not failed: the
    answer is 202 with the job as it stands, and no second job is needed.
    """
    store = FakeStore()
    service, store, _, _ = _service(
        store,
        caller=FakeCaller(delay_seconds=1.0, on_accepted=store.claim_as_the_function),
        call_start_timeout_seconds=0.01,
    )

    accepted = await service.submit(_request(), observability_context=None)

    assert (accepted.job_id, accepted.status) == (JOB_ID, HouseholdJobStatus.RUNNING)
    assert len(store.failed) == 1
    assert store.recorded == []


@pytest.mark.asyncio
async def test_a_refused_call_whose_failure_cannot_be_written_is_answered_pending():
    """The job exists, so the caller reads it rather than submitting again.

    A job no call started stays pending until the stuck-run sweep fails it.
    """
    service, store, _, _ = _service(
        FakeStore(fail_failure=DATABASE_ERROR),
        caller=FakeCaller(failure=ConnectionError("Modal is unreachable")),
    )

    accepted = await service.submit(_request(), observability_context=None)

    assert (accepted.job_id, accepted.status) == (JOB_ID, HouseholdJobStatus.PENDING)
    assert len(store.failed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "store",
    [
        FakeStore(job_read_failure=DATABASE_ERROR),
        # The failure write changed nothing, yet the job isn't found.
        FakeStore(claimed_by_function=True),
    ],
    ids=["read-fails", "job-not-found"],
)
async def test_a_job_whose_state_cannot_be_read_back_is_answered_pending(store):
    on_accepted = store.claim_as_the_function if not store.claimed_by_function else None
    service, store, _, _ = _service(
        store,
        caller=FakeCaller(delay_seconds=1.0, on_accepted=on_accepted),
        call_start_timeout_seconds=0.01,
    )

    accepted = await service.submit(_request(), observability_context=None)

    assert (accepted.job_id, accepted.status) == (JOB_ID, HouseholdJobStatus.PENDING)


def test_what_the_service_builds_itself_is_an_internal_error_when_refused():
    """A refused bundle is the service's fault, not the caller's household."""
    worker = _manifest_worker("us")
    broken = HouseholdWorker(
        application_name=worker.application_name,
        function_name=worker.function_name,
        bundle={"policyengine_version": "6.17.1"},  # pyright: ignore[reportArgumentType]  # a bundle the contract refuses
    )
    inputs = FakeStore().read_inputs(
        country="us",
        household_id=HOUSEHOLD_ID,
        policy_id=None,
        dynamic_id=None,
        policyengine_version="6.17.1",
    )

    with pytest.raises(HouseholdCalculationInternalError) as raised:
        prepare_household_job(_request(), broken, inputs, job_id=JOB_ID)

    assert "bundle" in str(raised.value)


@pytest.mark.asyncio
async def test_a_call_whose_id_cannot_be_recorded_is_still_accepted():
    """The household function claims a pending job with no call ID itself."""
    service, store, _, _ = _service(FakeStore(record_failure=DATABASE_ERROR))

    accepted = await service.submit(_request(), observability_context=None)

    assert (accepted.job_id, accepted.status) == (JOB_ID, HouseholdJobStatus.PENDING)
    assert store.failed == []


@pytest.mark.asyncio
async def test_a_job_the_function_claimed_first_is_answered_as_it_stands():
    service, _, _, _ = _service(FakeStore(recorded_status=HouseholdJobStatus.RUNNING))

    accepted = await service.submit(_request(), observability_context=None)

    assert accepted.status is HouseholdJobStatus.RUNNING


def _inline_request(**fields: Any) -> InlineHouseholdCalculationRequest:
    return InlineHouseholdCalculationRequest.model_validate(
        {"country": "us", "household": SITUATION, "year": 2026, **fields}
    )


@pytest.mark.asyncio
async def test_an_inline_household_is_calculated_without_reading_or_storing_rows():
    """Only the catalog version is read; the job names no household or policy.

    The job keeps the situation and parameter values in their own columns, and
    the calculation's options in ``request_data``.
    """
    service, store, workers, caller = _service()

    accepted = await service.submit(
        _inline_request(policy=REFORM, add_missing_variables=True),
        observability_context=None,
    )

    worker = _manifest_worker("us")
    assert accepted == HouseholdCalculationAccepted(
        job_id=JOB_ID, status=HouseholdJobStatus.PENDING
    )
    assert workers.countries == ["us"]
    assert store.reads == []
    assert store.catalog_reads == [{"country": "us", "policyengine_version": "6.17.1"}]
    assert store.created == [
        NewHouseholdJob(
            id=JOB_ID,
            country="us",
            household_id=None,
            policy_id=None,
            dynamic_id=None,
            year=2026,
            request_data={"country": "us", "year": 2026, "add_missing_variables": True},
            tax_benefit_model_version_id=CATALOG_VERSION_ID,
            country_package_version="2.2.1",
            policyengine_version="6.17.1",
            household_situation=SITUATION,
            policy_parameter_values=REFORM,
        )
    ]
    (call,) = caller.calls
    assert call["household_job_id"] == JOB_ID
    assert call["payload"] == HouseholdExecutionRequest.model_validate(
        {
            "calculation_id": JOB_ID,
            "country": "us",
            "year": "2026",
            "household": SITUATION,
            **_expected_policy_fields(REFORM),
            "add_missing_variables": True,
            "bundle": worker.bundle,
        }
    ).model_dump(mode="json")
    assert "spm" not in call["payload"]
    assert store.recorded == [(JOB_ID, "fc-household-1")]


@pytest.mark.asyncio
async def test_the_household_function_receives_the_inline_situation_unchanged():
    """Keys keep the caller's order, numbers their types, and axes stay inside.

    Plain values and values by year or by month pass as given. An axis's
    keys keep the order the caller gave them in, here the app's household
    codec's, which is not the contract model's.
    """
    situation = {
        "people": {
            "you": {"employment_income": {"2026": 30_000.5}, "age": {"2026": 40}},
            "partner": {
                "age": 38,
                "employment_income": {"2026-01": 1_000, "2026-02": 1_250.5},
            },
        },
        "tax_units": {"your tax unit": {"members": ["partner", "you"]}},
        "households": {
            "your household": {
                "members": ["you", "partner"],
                "household_net_income": {"2026": None},
            }
        },
        "axes": [
            [
                {
                    "name": "employment_income",
                    "period": "2026",
                    "min": 0,
                    "max": 60_000,
                    "count": 3,
                }
            ]
        ],
    }
    service, _, _, caller = _service()

    await service.submit(
        _inline_request(household=situation), observability_context=None
    )

    household = caller.calls[0]["payload"]["household"]
    assert json.dumps(household) == json.dumps(situation)


@pytest.mark.asyncio
async def test_current_law_is_an_inline_household_without_a_policy():
    service, store, _, caller = _service()

    await service.submit(_inline_request(), observability_context=None)

    (job,) = store.created
    assert job.request_data == {"country": "us", "year": 2026}
    assert job.household_situation == SITUATION
    # No parameter values were sent, so none are kept.
    assert job.policy_parameter_values is None
    assert caller.calls[0]["payload"]["policy"] == {"parameters": {}}


@pytest.mark.asyncio
async def test_axes_given_on_the_request_join_the_inline_situation():
    """The job keeps the situation as sent, and the axes with the options."""
    axes = [[{"name": "employment_income", "count": 5, "min": 0, "max": 80_000}]]
    service, store, _, caller = _service()

    await service.submit(_inline_request(axes=axes), observability_context=None)

    assert caller.calls[0]["payload"]["household"] == {**SITUATION, "axes": axes}
    (job,) = store.created
    assert job.household_situation == SITUATION
    assert job.request_data["axes"] == axes


@pytest.mark.asyncio
async def test_an_inline_households_listed_variables_reach_its_function_and_job():
    """The job keeps the list with the options, apart from the situation."""
    service, store, _, caller = _service()

    await service.submit(
        _inline_request(variables=LISTED_VARIABLES), observability_context=None
    )

    payload = caller.calls[0]["payload"]
    assert payload["variables"] == LISTED_VARIABLES
    assert payload["household"] == SITUATION
    (job,) = store.created
    assert job.request_data == {
        "country": "us",
        "year": 2026,
        "variables": LISTED_VARIABLES,
    }


@pytest.mark.parametrize("build_request", [_request, _inline_request])
def test_listed_variables_with_add_missing_variables_are_refused(build_request):
    with pytest.raises(ValidationError, match="add_missing_variables"):
        build_request(variables=LISTED_VARIABLES, add_missing_variables=True)


@pytest.mark.asyncio
async def test_axes_given_both_in_the_situation_and_on_the_request_are_refused():
    axes = [[{"name": "employment_income", "count": 5, "min": 0, "max": 80_000}]]
    service, store, _, caller = _service()

    with pytest.raises(HouseholdCalculationUnprocessableError) as raised:
        await service.submit(
            _inline_request(household={**SITUATION, "axes": axes}, axes=axes),
            observability_context=None,
        )

    assert raised.value.reasons == (
        UnprocessableReason(
            loc=("body", "axes"),
            msg="axes are given both in household and as axes; give them once",
            type="axes_given_twice",
        ),
    )
    assert store.catalog_reads == []
    assert store.created == []
    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spm_fields", "expected_spm"),
    [
        ({"spm": {"scenario": "zero_real"}}, {"scenario": "zero_real"}),
        # No household is stored, so there is no saved selection to use.
        ({}, None),
    ],
)
async def test_an_inline_households_spm_settings_come_from_the_request_alone(
    spm_fields, expected_spm
):
    service, _, _, caller = _service()

    await service.submit(_inline_request(**spm_fields), observability_context=None)

    payload = caller.calls[0]["payload"]
    assert payload.get("spm") == expected_spm
    assert payload["spm_selection_source"] == "request"


def _situation_with_people(count: int) -> dict[str, Any]:
    """Return a situation of ``count`` people and no groups."""
    return {
        "people": {f"person {number}": {"age": {"2026": 40}} for number in range(count)}
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fields", "location"),
    [
        # A group without members.
        (
            {"household": {**SITUATION, "families": {"your family": {}}}},
            ("body", "household", "families", "your family", "members"),
        ),
        # No people at all.
        ({"household": {"households": {}}}, ("body", "household", "people")),
        # More people than the household contract takes.
        (
            {"household": _situation_with_people(MAXIMUM_PEOPLE + 1)},
            ("body", "household", "people"),
        ),
        # A parameter value that is an object.
        (
            {"policy": {CTC_AMOUNT: {"2026-01-01.2200-12-31": {"a": 1}}}},
            ("body", "policy", CTC_AMOUNT, "2026-01-01.2200-12-31"),
        ),
        # Axes inside the situation are the situation's.
        (
            {
                "household": {
                    **SITUATION,
                    "axes": [[{"name": "age", "count": 0, "min": 0, "max": 1}]],
                }
            },
            ("body", "household", "axes"),
        ),
    ],
)
async def test_what_the_contract_refuses_in_an_inline_body_is_named_by_its_field(
    fields, location
):
    service, store, _, caller = _service()

    with pytest.raises(HouseholdCalculationUnprocessableError) as raised:
        await service.submit(_inline_request(**fields), observability_context=None)

    assert {reason.loc[: len(location)] for reason in raised.value.reasons} == {
        location
    }
    assert store.created == []
    assert caller.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "expected", "code"),
    [
        (
            UnknownCatalogVersionError("us has no catalog version for .py 6.17.1"),
            HouseholdCalculationRefusedError,
            "unknown_catalog_version",
        ),
        (DATABASE_ERROR, HouseholdCalculationUnavailableError, "database_unavailable"),
    ],
)
async def test_an_inline_household_needs_the_default_workers_catalog_version(
    failure, expected, code
):
    service, store, _, caller = _service(FakeStore(catalog_failure=failure))

    with pytest.raises(expected) as raised:
        await service.submit(_inline_request(), observability_context=None)

    assert raised.value.code == code
    assert store.created == []
    assert caller.calls == []


def _record(job_id: UUID, **changes: Any) -> HouseholdJobRecord:
    values = {
        "id": job_id,
        "status": HouseholdJobStatus.SUCCEEDED,
        "country": "us",
        "household_id": HOUSEHOLD_ID,
        "policy_id": None,
        "dynamic_id": None,
        "year": 2026,
        "request_data": {},
        "tax_benefit_model_version_id": CATALOG_VERSION_ID,
        "country_package_version": "2.2.1",
        "policyengine_version": "6.17.1",
        "modal_call_id": "fc-1",
        "result": {"status": "succeeded"},
        "error_message": None,
        "created_at": datetime(2026, 11, 10, tzinfo=UTC),
        "started_at": datetime(2026, 11, 10, tzinfo=UTC),
        "completed_at": datetime(2026, 11, 10, tzinfo=UTC),
        **changes,
    }
    return HouseholdJobRecord(**values)


@pytest.mark.asyncio
async def test_a_job_is_read_as_it_stands_and_an_unknown_one_as_none():
    service, _, _, _ = _service(FakeStore(stored_job=_record(JOB_ID)))

    assert await service.read(JOB_ID) == _record(JOB_ID)
    assert await service.read(uuid4()) is None


@pytest.mark.asyncio
async def test_a_job_that_cannot_be_read_is_unavailable():
    service, _, _, _ = _service(FakeStore(read_failure=DATABASE_ERROR))

    with pytest.raises(HouseholdCalculationUnavailableError) as raised:
        await service.read(JOB_ID)

    assert raised.value.code == "database_unavailable"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "caller", "event", "error_type"),
    [
        (
            FakeStore(),
            FakeCaller(failure=ConnectionError("Modal is unreachable")),
            "household_call_unconfirmed",
            "ConnectionError",
        ),
        (
            FakeStore(fail_failure=DATABASE_ERROR),
            FakeCaller(failure=ConnectionError("Modal is unreachable")),
            "household_job_not_failed",
            "OperationalError",
        ),
        (
            FakeStore(claimed_by_function=True, job_read_failure=DATABASE_ERROR),
            FakeCaller(failure=ConnectionError("Modal is unreachable")),
            "household_job_not_read",
            "OperationalError",
        ),
        (
            FakeStore(record_failure=DATABASE_ERROR),
            FakeCaller(),
            "household_call_not_recorded",
            "OperationalError",
        ),
    ],
    ids=["unconfirmed", "not-failed", "not-read", "not-recorded"],
)
async def test_a_household_jobs_log_names_its_row_in_the_emitted_fields(
    caplog, store, caller, event, error_type
):
    # The runtime's log handler emits only ``policyengine_attributes``, and
    # drops a key naming a household, so the job is named by its table and row.
    service, _, _, _ = _service(store, caller=caller)

    # A failed job is answered with an error; the others are accepted.
    with caplog.at_level(logging.INFO), suppress(HouseholdCalculationUnavailableError):
        await service.submit(_request(), observability_context=None)

    (record,) = [item for item in caplog.records if item.getMessage() == event]
    assert record.policyengine_attributes == {
        "database_table": "household_jobs",
        "database_row_id": str(JOB_ID),
        "error_type": error_type,
    }
