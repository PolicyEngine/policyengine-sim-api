"""Request and response models of the household calculation routes.

A submission either names a stored household, and optionally a stored policy
and dynamic, by ID, or gives the household and its policy's parameter values
in the request, as API v1's ``/calculate`` takes them. For a stored household
the Simulation Entrypoint reads the rows from API v1's tables itself and
calculates the household's ``default_year``; for a household in the request it
stores no household or policy and calculates the request's ``year``. Either
runs on the v2 worker of the .py version the request names, or on the v2
version manifest's default worker when it names none
(``requested_versions``). Each submission creates a ``household_jobs`` row,
which a household function on Modal calculates; the read route returns it as
it stands.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from policyengine_simulation_contract.household_execution import (
    Axes,
    ListedVariables,
    refuse_listed_variables_with_every_variable,
)
from policyengine_simulation_contract.installed_bundle import CountryId
from policyengine_simulation_persistence import LATEST_YEAR, HouseholdJobStatus
from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    JsonValue,
    Tag,
    ValidationInfo,
    field_validator,
)
from pydantic.json_schema import SkipJsonSchema

from policyengine_simulation_entry.requested_versions import (
    RequestedVersionsRefusalCode,
    VersionedRequest,
)

# Why a submission is refused (400): a row it names, or the household
# function it needs, does not exist, or its dynamic has no values this
# release reads.
HouseholdRefusalCode = Literal[
    RequestedVersionsRefusalCode,
    # The country has no catalog version for the worker's .py version.
    "unknown_catalog_version",
    "unknown_household",
    "unknown_policy",
    # The country has no such dynamic: a dynamic of another country included.
    "unknown_dynamic",
    # The dynamic has no parameter values this release reads, so it is not
    # applied as current law: the service's state, as for economy routes.
    "dynamic_without_values",
    # The worker has no household function for the country.
    "no_household_function",
    # The database refused the job: a row it names was deleted after the reads.
    "missing_reference",
]
# Why a route cannot answer now (503); retry after ``Retry-After`` seconds.
# A submission answered with one of these created no job that will run.
HouseholdUnavailableCode = Literal[
    # The service has no database or v2 Modal environment configured.
    "not_configured",
    "manifest_unavailable",
    # The database could not be read, or the job's insert failed: nothing
    # was written.
    "database_unavailable",
    # Modal refused the household function's call, or did not accept it in
    # time; the job was failed at once.
    "modal_call_refused",
]
# The service failed unexpectedly, built a household function request its
# contract refuses, or could not confirm the commit of a job it may have
# created.
HouseholdInternalCode = Literal["internal_error"]
# Every code a household route's error answer carries.
HouseholdErrorCode = Literal[
    HouseholdRefusalCode,
    HouseholdUnavailableCode,
    HouseholdInternalCode,
    "unknown_household_job",
]


def _omit_spm_default(schema: dict[str, Any]) -> None:
    """Leave out the null default: omit ``spm`` to send no settings."""
    schema.pop("default", None)


def _refuse_null_spm(value: object) -> object:
    """Refuse an explicit null; omit ``spm`` to send no settings."""
    if value is None:
        msg = "spm must be an object when given; omit it to send no settings"
        raise ValueError(msg)
    return value


_LISTED_VARIABLES_DESCRIPTION = (
    "The variables to calculate, each named once: each is added for the "
    "calculation year wherever the household has no value for it in that "
    "year, and calculated; every value the household gives is kept. Without "
    "it, the household's own null values are calculated, or every variable "
    "with add_missing_variables, which can't be sent with it. With axes, "
    "every variable in the household is calculated at every point."
)


def _refuse_variables_with_every_variable(
    listed: tuple[str, ...] | None, info: ValidationInfo
) -> tuple[str, ...] | None:
    """Refuse ``variables`` beside ``add_missing_variables``, located at the list."""
    return refuse_listed_variables_with_every_variable(
        listed, add_missing_variables=info.data.get("add_missing_variables")
    )


class HouseholdCalculationRequest(VersionedRequest):
    """A stored household to calculate under one stored policy, or current law.

    It may also name a stored dynamic, whose model assumptions apply too.

    ``household_id``, ``policy_id`` (omitted or null for current law) and
    ``dynamic_id`` (omitted or null for none) name API v1's rows of
    ``country``; the dynamic's values are applied with the policy's, and
    neither may set a parameter the other sets. The calculation is for the
    household's ``default_year``.
    ``add_missing_variables`` adds every yearly, monthly and eternal variable
    the household lacks, as the Public API's ``/calculate-full`` does;
    ``variables`` instead lists the variables to calculate, each wherever the
    household has no value for it in that year. A request gives at most one
    of the two. ``axes`` vary the stored household's inputs across points,
    within the household contract's limits.

    ``spm`` holds SPM settings as an object, which the household function
    checks with the Public API's SPM error codes. Omit it to use the
    household's saved selection, or, without one, the bundle's certified
    defaults; an explicit null is refused.
    """

    country: CountryId
    household_id: UUID
    policy_id: UUID | None = None
    dynamic_id: UUID | None = None
    add_missing_variables: bool = False
    # Declared after add_missing_variables: its validator reads that value.
    variables: ListedVariables | None = Field(
        default=None, description=_LISTED_VARIABLES_DESCRIPTION
    )
    axes: Axes = None
    spm: dict[str, JsonValue] | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "SPM settings as the household contract takes them, as an object. "
            "Omit to use the household's saved selection or the bundle's "
            "defaults; null is refused."
        ),
        json_schema_extra=_omit_spm_default,
    )

    @field_validator("variables")
    @classmethod
    def refuse_variables_with_every_variable(
        cls, listed: tuple[str, ...] | None, info: ValidationInfo
    ) -> tuple[str, ...] | None:
        """Refuse ``variables`` beside ``add_missing_variables``."""
        return _refuse_variables_with_every_variable(listed, info)

    @field_validator("spm", mode="before")
    @classmethod
    def refuse_null_spm(cls, value: object) -> object:
        """Refuse an explicit null; omit ``spm`` to send no settings."""
        return _refuse_null_spm(value)

    @property
    def spm_requested(self) -> bool:
        """Whether the request sent SPM settings, rather than leaving them out."""
        return "spm" in self.model_fields_set


class InlineHouseholdCalculationRequest(VersionedRequest):
    """A household given in the request, to calculate under its own policy.

    ``household`` is the household situation as API v1's ``/calculate``
    takes it: ``people`` and each group entity collection by its plural, each
    group listing its ``members``, values by period, and optionally ``axes``.
    ``policy`` maps each changed parameter path to its values by period, as
    ``/calculate``'s policy does; omit it, or send null, for current law. The
    household function receives both unchanged, and reports a variable or
    parameter its country model lacks. The household contract's limits apply
    before anything is written. Nothing is stored apart from the job, which
    keeps the situation and parameter values as sent, and the options; the
    job names no household, policy or dynamic.

    ``year`` is the calculation year: the period of the variables
    ``add_missing_variables`` adds, or ``variables`` lists, and of any value
    or axis the household gives without a period. A request gives at most one
    of ``add_missing_variables`` and ``variables``. ``axes`` may be given here
    or inside ``household``, not in both. ``spm`` holds SPM settings as an object;
    omit it to use the bundle's certified defaults; an explicit null is
    refused.
    """

    country: CountryId
    household: dict[str, JsonValue] = Field(
        description=(
            "The household situation as API v1's /calculate takes it: people "
            "and each group entity collection by its plural, and optionally axes"
        )
    )
    policy: dict[str, dict[str, JsonValue]] | None = Field(
        default=None,
        description=(
            "Each changed parameter path's values by period, as /calculate's "
            "policy; omit or null for current law"
        ),
    )
    year: int = Field(
        ge=1900,
        le=LATEST_YEAR,
        description=(
            "The calculation year: the period of added variables and of values "
            "and axes the household gives without a period"
        ),
    )
    add_missing_variables: bool = False
    # Declared after add_missing_variables: its validator reads that value.
    variables: ListedVariables | None = Field(
        default=None, description=_LISTED_VARIABLES_DESCRIPTION
    )
    axes: Axes = None
    spm: dict[str, JsonValue] | SkipJsonSchema[None] = Field(
        default=None,
        description=(
            "SPM settings as the household contract takes them, as an object. "
            "Omit to use the bundle's defaults; null is refused."
        ),
        json_schema_extra=_omit_spm_default,
    )

    @field_validator("variables")
    @classmethod
    def refuse_variables_with_every_variable(
        cls, listed: tuple[str, ...] | None, info: ValidationInfo
    ) -> tuple[str, ...] | None:
        """Refuse ``variables`` beside ``add_missing_variables``."""
        return _refuse_variables_with_every_variable(listed, info)

    @field_validator("spm", mode="before")
    @classmethod
    def refuse_null_spm(cls, value: object) -> object:
        """Refuse an explicit null; omit ``spm`` to send no settings."""
        return _refuse_null_spm(value)

    @property
    def spm_requested(self) -> bool:
        """Whether the request sent SPM settings, rather than leaving them out."""
        return "spm" in self.model_fields_set


# Which body a submission is, by the field naming its household: the tags
# Pydantic puts first in the location of a refused field, which the route
# leaves out again.
STORED_HOUSEHOLD_TAG = "stored"
INLINE_HOUSEHOLD_TAG = "inline"
# The error type of a body that names its household both ways or neither.
HOUSEHOLD_SOURCE_ERROR = "household_source"


def household_source(body: object) -> str | None:
    """Return which body ``body`` is: a stored household's or an inline one's.

    A body with ``household_id`` names a stored household, one with
    ``household`` gives it; a body with both, or neither, is neither, and
    is refused.
    """
    if isinstance(body, HouseholdCalculationRequest):
        return STORED_HOUSEHOLD_TAG
    if isinstance(body, InlineHouseholdCalculationRequest):
        return INLINE_HOUSEHOLD_TAG
    if not isinstance(body, dict):
        return None
    names_stored = "household_id" in body
    gives_inline = "household" in body
    if names_stored == gives_inline:
        return None
    return STORED_HOUSEHOLD_TAG if names_stored else INLINE_HOUSEHOLD_TAG


# The body of ``POST /household-calculations``.
HouseholdCalculationBody = Annotated[
    Annotated[HouseholdCalculationRequest, Tag(STORED_HOUSEHOLD_TAG)]
    | Annotated[InlineHouseholdCalculationRequest, Tag(INLINE_HOUSEHOLD_TAG)],
    Discriminator(
        household_source,
        custom_error_type=HOUSEHOLD_SOURCE_ERROR,
        custom_error_message=(
            "Name a stored household with household_id or give one in household"
        ),
    ),
]


class HouseholdCalculationAccepted(BaseModel):
    """The household job a submission created, and its status as it stands.

    Poll ``GET /household-calculations/{job_id}`` until the status is
    ``succeeded`` or ``failed``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: UUID
    status: HouseholdJobStatus


class HouseholdCalculationState(BaseModel):
    """A household job as it stands.

    ``result`` is the household function's outcome document once it has
    finished, as the household contract defines it: a
    ``HouseholdExecutionResult`` (``status`` ``succeeded``, with the
    calculated household in ``output``) or a ``HouseholdExecutionFailure``
    (``status`` ``failed``, with the reason in ``error``). ``error_message``
    summarizes a failure in one line; a job that failed before its function
    ran has an ``error_message`` and no ``result``. A job of a household
    given in the request has no ``household_id``, ``policy_id`` or
    ``dynamic_id``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    job_id: UUID
    status: HouseholdJobStatus
    country: str
    household_id: UUID | None
    policy_id: UUID | None
    dynamic_id: UUID | None
    year: int
    policyengine_version: str
    country_package_version: str
    result: dict[str, JsonValue] | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None


class HouseholdCalculationError(BaseModel):
    """Why a household route refused a request or cannot answer now.

    ``household_job_id`` is set only with ``modal_call_refused``: it names
    the job the service created and then failed, because Modal refused the
    household function's call or didn't accept it in time.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    code: HouseholdErrorCode
    detail: str
    household_job_id: UUID | None = None


class HouseholdRequestReason(BaseModel):
    """One reason a request cannot be calculated, as FastAPI writes a field error.

    ``loc`` starts with the request field the reason traces to. FastAPI's own
    field errors may also carry ``input`` and ``ctx``.
    """

    model_config = ConfigDict(extra="allow", frozen=True)

    loc: list[str | int]
    msg: str
    type: str


class HouseholdRequestUnprocessable(BaseModel):
    """A request that cannot be calculated (422), one reason per refused field.

    Request fields FastAPI refuses, and stored data that cannot be
    calculated, share this shape: a household without a default year, a
    policy or dynamic setting parameters the catalog version lacks, a
    dynamic setting a parameter the policy also sets, a household, policy or
    dynamic value the household contract refuses, a household given in the
    request that the household contract refuses, or axes given both in it
    and beside it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    detail: list[HouseholdRequestReason]
