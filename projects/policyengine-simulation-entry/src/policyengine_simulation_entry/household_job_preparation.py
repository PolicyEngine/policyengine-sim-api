"""Build a submission's household job and its household function's request.

A submission names a stored household (``HouseholdCalculationRequest``) or
gives one (``InlineHouseholdCalculationRequest``):

- ``prepare_household_job`` builds a stored household's job from the rows
  the store read: the household's document as a situation, for its
  ``default_year``, under the stored policy's and dynamic's values together.
- ``prepare_inline_household_job`` builds the job of a household given in
  the request, which needs no row but the catalog version: the situation goes
  to the household function unchanged, with the request's ``axes`` added
  when they are given beside it, under the request's parameter values, for
  the request's ``year``. The job names no household, policy or dynamic: it
  keeps the situation and parameter values as received in their own columns,
  and the calculation's options in ``request_data``.

A job records the versions it runs on in columns of their own, so
``request_data`` holds none of the versions the request named.

Either raises HouseholdCalculationUnprocessableError for what the household
contract refuses, each reason located at the request field it traces to, and
HouseholdCalculationInternalError for a field the service built that the
contract refuses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from policyengine_simulation_contract.household_execution import (
    HouseholdExecutionRequest,
)
from policyengine_simulation_persistence import NewHouseholdJob
from pydantic import ValidationError

from policyengine_simulation_entry.household_contract_fields import (
    inline_request_location,
    job_policy_fields,
    request_field_of,
)
from policyengine_simulation_entry.household_conversion import (
    UnreadableHouseholdError,
    household_situation,
    saved_spm_selection,
)
from policyengine_simulation_entry.requested_versions import REQUESTED_VERSION_FIELDS

if TYPE_CHECKING:
    from uuid import UUID

    from policyengine_simulation_persistence import HouseholdCalculationInputs

    from policyengine_simulation_entry.household_api_models import (
        HouseholdCalculationRequest,
        InlineHouseholdCalculationRequest,
    )
    from policyengine_simulation_entry.household_workers import HouseholdWorker


# The request fields a job keeps in columns of their own, apart from its
# options: its versions, and for a household given in the request, the
# household and its policy's values.
_KEPT_VERSIONS: Final[set[str]] = set(REQUESTED_VERSION_FIELDS)
_KEPT_DOCUMENTS: Final[set[str]] = {"household", "policy"}


@dataclass(frozen=True)
class UnprocessableReason:
    """One reason a submission cannot be calculated, as FastAPI writes a field error."""

    loc: tuple[str | int, ...]
    msg: str
    type: str


class HouseholdCalculationUnprocessableError(Exception):
    """What a submission names or gives cannot be calculated."""

    def __init__(self, reasons: tuple[UnprocessableReason, ...]) -> None:
        """Keep every reason, in order."""
        super().__init__("; ".join(reason.msg for reason in reasons))
        self.reasons = reasons


class HouseholdCalculationInternalError(Exception):
    """The service built a household function request its contract refuses.

    The message names each refused field the service built, never a value.
    """


@dataclass(frozen=True)
class PreparedHouseholdJob:
    """A household job ready to create, and the call that calculates it."""

    job: NewHouseholdJob
    payload: dict[str, Any]


def _built_wrong(fields: list[str]) -> HouseholdCalculationInternalError:
    msg = (
        "the household function's request has fields the service built "
        f"wrong: {', '.join(fields)}"
    )
    return HouseholdCalculationInternalError(msg)


def _contract_reasons(
    error: ValidationError,
    request: HouseholdCalculationRequest,
    dynamic_parameters: frozenset[str],
) -> tuple[UnprocessableReason, ...]:
    """Name each field the contract refuses by the request field it traces to.

    A value of one of ``dynamic_parameters`` traces to ``dynamic_id``. Raise
    HouseholdCalculationInternalError when the contract refuses a field the
    service builds itself, which is no fault of the caller's.
    """
    reasons = []
    built_wrong = []
    for item in error.errors():
        location = tuple(item["loc"])
        request_field = request_field_of(
            location,
            spm_from_request=request.spm_requested,
            dynamic_parameters=dynamic_parameters,
        )
        if request_field is None:
            built_wrong.append(".".join(str(part) for part in location) or "request")
            continue
        reasons.append(
            UnprocessableReason(
                loc=("body", request_field, *location),
                msg=item["msg"],
                type=item["type"],
            )
        )
    if built_wrong:
        raise _built_wrong(built_wrong)
    return tuple(reasons)


def _spm_fields(
    request: HouseholdCalculationRequest, document: dict[str, Any]
) -> dict[str, object]:
    """Return the contract's SPM fields: the request's, else the saved selection."""
    if request.spm_requested:
        return {"spm": request.spm, "spm_selection_source": "request"}
    saved = saved_spm_selection(document)
    if saved is None:
        return {}
    return {"spm": saved, "spm_selection_source": "saved_household"}


def prepare_household_job(
    request: HouseholdCalculationRequest,
    worker: HouseholdWorker,
    inputs: HouseholdCalculationInputs,
    *,
    job_id: UUID,
) -> PreparedHouseholdJob:
    """Build the job and the household function's request from the stored rows.

    Raise HouseholdCalculationUnprocessableError for a household without a
    default year or a document that cannot be read, and for anything the
    household contract refuses.
    """
    household = inputs.household
    if household.default_year is None:
        raise HouseholdCalculationUnprocessableError(
            (
                UnprocessableReason(
                    loc=("body", "household_id"),
                    msg="the household has no default year to calculate",
                    type="household_without_default_year",
                ),
            )
        )
    try:
        situation = household_situation(request.country, household.document)
    except UnreadableHouseholdError as error:
        raise HouseholdCalculationUnprocessableError(
            (
                UnprocessableReason(
                    loc=("body", "household_id"),
                    msg=str(error),
                    type="household_unreadable",
                ),
            )
        ) from None
    try:
        contract_request = HouseholdExecutionRequest.model_validate(
            {
                "calculation_id": job_id,
                "country": request.country,
                # The household's default year, as a situation's period key.
                "year": str(household.default_year),
                "household": (
                    situation
                    if request.axes is None
                    else {**situation, "axes": request.axes}
                ),
                **job_policy_fields(reform=inputs.reform.values),
                "add_missing_variables": request.add_missing_variables,
                "variables": request.variables,
                "bundle": worker.bundle,
                **_spm_fields(request, household.document),
            }
        )
    except ValidationError as error:
        raise HouseholdCalculationUnprocessableError(
            _contract_reasons(error, request, inputs.reform.dynamic_parameters)
        ) from None
    return PreparedHouseholdJob(
        job=NewHouseholdJob(
            id=job_id,
            country=request.country,
            household_id=request.household_id,
            policy_id=request.policy_id,
            dynamic_id=request.dynamic_id,
            year=household.default_year,
            request_data=request.model_dump(
                mode="json", exclude_unset=True, exclude=_KEPT_VERSIONS
            ),
            tax_benefit_model_version_id=inputs.catalog_version_id,
            country_package_version=worker.bundle.country_package_version,
            policyengine_version=worker.bundle.policyengine_version,
        ),
        payload=contract_request.model_dump(mode="json"),
    )


def _inline_contract_reasons(
    error: ValidationError, *, axes_from_request: bool
) -> tuple[UnprocessableReason, ...]:
    """Locate each field the contract refuses in a household given in the request.

    Raise HouseholdCalculationInternalError when the contract refuses a field
    the service builds itself.
    """
    reasons = []
    built_wrong = []
    for item in error.errors():
        location = tuple(item["loc"])
        request_location = inline_request_location(
            location, axes_from_request=axes_from_request
        )
        if request_location is None:
            built_wrong.append(".".join(str(part) for part in location) or "request")
            continue
        reasons.append(
            UnprocessableReason(
                loc=request_location, msg=item["msg"], type=item["type"]
            )
        )
    if built_wrong:
        raise _built_wrong(built_wrong)
    return tuple(reasons)


def refuse_axes_given_twice(request: InlineHouseholdCalculationRequest) -> None:
    """Refuse axes given both in the request's situation and beside it.

    Raise HouseholdCalculationUnprocessableError, located at the body's ``axes``.
    """
    if request.axes is not None and request.household.get("axes") is not None:
        raise HouseholdCalculationUnprocessableError(
            (
                UnprocessableReason(
                    loc=("body", "axes"),
                    msg="axes are given both in household and as axes; give them once",
                    type="axes_given_twice",
                ),
            )
        )


def prepare_inline_household_job(
    request: InlineHouseholdCalculationRequest,
    worker: HouseholdWorker,
    *,
    catalog_version_id: UUID,
    job_id: UUID,
) -> PreparedHouseholdJob:
    """Build the job and the household function's request from the request alone.

    The household function receives the request's situation as sent, with
    the request's ``axes`` added when they are given beside it, and its
    parameter values as the job's one policy. The household contract checks
    the request first, but the payload carries the situation itself, not the
    contract's copy of it, which writes each axis's keys in its own order. Raise
    HouseholdCalculationUnprocessableError for axes given both in the
    situation and beside it, and for anything the household contract refuses.
    """
    refuse_axes_given_twice(request)
    situation = request.household
    axes_from_request = request.axes is not None
    household_sent = (
        {**situation, "axes": request.model_dump(mode="json", include={"axes"})["axes"]}
        if axes_from_request
        else situation
    )
    try:
        contract_request = HouseholdExecutionRequest.model_validate(
            {
                "calculation_id": job_id,
                "country": request.country,
                # The request's year, as a situation's period key.
                "year": str(request.year),
                "household": household_sent,
                **job_policy_fields(reform=request.policy or {}),
                "add_missing_variables": request.add_missing_variables,
                "variables": request.variables,
                "bundle": worker.bundle,
                # No household is stored, so no saved selection applies.
                **(
                    {"spm": request.spm, "spm_selection_source": "request"}
                    if request.spm_requested
                    else {}
                ),
            }
        )
    except ValidationError as error:
        raise HouseholdCalculationUnprocessableError(
            _inline_contract_reasons(error, axes_from_request=axes_from_request)
        ) from None
    return PreparedHouseholdJob(
        job=NewHouseholdJob(
            id=job_id,
            country=request.country,
            household_id=None,
            policy_id=None,
            dynamic_id=None,
            year=request.year,
            request_data=request.model_dump(
                mode="json",
                exclude_unset=True,
                exclude=_KEPT_DOCUMENTS | _KEPT_VERSIONS,
            ),
            tax_benefit_model_version_id=catalog_version_id,
            country_package_version=worker.bundle.country_package_version,
            policyengine_version=worker.bundle.policyengine_version,
            household_situation=request.household,
            policy_parameter_values=request.policy,
        ),
        payload={
            **contract_request.model_dump(mode="json"),
            "household": household_sent,
        },
    )
