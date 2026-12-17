"""Simulation Entry schemas that are not part of the public gateway contract."""

from __future__ import annotations

from typing import Literal, TypedDict
from uuid import UUID

from policyengine_simulation_contract.run_contracts import (
    ComparisonReportRecord,
    ComparisonRunLifecycleStatus,
    ComparisonSimulationRecord,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator


class CallerIdentity(BaseModel):
    """Validated identity claims from an inbound Auth0 access token.

    Aliased fields are read only by their registered JWT claim names, never by
    field name: a token's ``grant_types`` or ``subject`` claim must not stand
    in for ``gty`` or ``sub``, because those decide whether ``scope`` counts.
    """

    subject: str | None = Field(default=None, alias="sub")
    issuer: str = Field(alias="iss")
    audience: str | list[str] = Field(alias="aud")
    expires_at: int = Field(alias="exp")
    issued_at: int | None = Field(default=None, alias="iat")
    scope: str | None = None
    permissions: list[str] | None = None
    authorized_party: str | None = Field(default=None, alias="azp")
    grant_types: tuple[str, ...] = Field(default=(), alias="gty")

    model_config = ConfigDict(extra="ignore")

    @field_validator("grant_types", mode="before")
    @classmethod
    def _grant_types_from_claim(cls, claim: object) -> tuple[str, ...]:
        """Read ``gty`` as a string or a list of strings.

        Auth0 may issue it as a list (for example a refresh-token grant). Any
        other shape is ignored rather than rejecting an otherwise valid token,
        because the claim only widens what ``scope`` may grant.
        """
        if isinstance(claim, str):
            return (claim,)
        if isinstance(claim, list):
            return tuple(item for item in claim if isinstance(item, str))
        return ()


class BackendServiceToken(BaseModel):
    """Auth0 client-credentials response used for old-gateway calls."""

    access_token: str = Field(min_length=1)
    expires_in: int = Field(ge=1)


type BackendJobState = Literal[
    "submitted",
    "pending",
    "queued",
    "running",
    "complete",
    "failed",
    "cancelled",
]


class BackendTelemetryPayload(BaseModel):
    """Response fields that are safe and useful for proxy telemetry."""

    status: BackendJobState | None = None
    job_id: str | None = None
    batch_job_id: str | None = None


class RequestIdentifiers(TypedDict, total=False):
    """Identifiers captured from a templated request route."""

    job_id: str
    batch_job_id: str
    evaluation_id: str


class BackendTelemetryAttributes(TypedDict, total=False):
    """Structured fields emitted for one old-gateway response."""

    request_id: str
    route: str
    method: str
    status_code: int
    elapsed_ms: float
    job_id: str
    batch_job_id: str
    job_state: BackendJobState


# TEMPORARY(API v2 comparison): Remove these operator-only HTTP models when Stage 14
# replaces the comparison tables with authoritative report submission and polling.
class TemporaryStage12SubmissionResponse(BaseModel):
    """Acknowledgement for one temporary direct API v2 report submission."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    evaluation_id: UUID
    status: ComparisonRunLifecycleStatus
    poll_url: str


class TemporaryStage12ReportResponse(BaseModel):
    """Temporary parent and child execution metadata; never report contents."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    report: ComparisonReportRecord
    simulations: tuple[ComparisonSimulationRecord, ...]


class SimulationDatabaseReadiness(BaseModel):
    """The simulation service's database, as the readiness check found it.

    ``reachable`` says whether the check succeeded within its time limit:
    false when the database wasn't reached, refused the role's login, or
    didn't answer in time. ``has_required_privileges`` says whether the role
    holds every privilege the service needs, or is null when the check failed.
    The route is public, so it names neither the failure nor the missing
    privileges; the service's log does. A check that reached the database
    answers for 30 seconds, so the answer may be that old; a failed check isn't
    reused. Neither changes ``status``: no old-gateway or comparison route
    uses this database.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    reachable: bool
    has_required_privileges: bool | None


class SimulationEntrypointReadinessResponse(BaseModel):
    """Old-gateway readiness, plus the database check when one is configured."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["ready", "not_ready"]
    simulation_database: SimulationDatabaseReadiness | None = None
