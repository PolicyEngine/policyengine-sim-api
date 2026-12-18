"""The entrypoint's backend calls and response telemetry."""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NamedTuple, Protocol

from fastapi.responses import JSONResponse, Response
from policyengine_simulation_contract.json_types import JsonObject
from policyengine_simulation_observability.identifiers import (
    OBSERVABILITY_ID_HEADER,
    normalize_observability_id,
    resolve_observability_id,
)
from pydantic import BaseModel, TypeAdapter, ValidationError

from policyengine_simulation_entry.backend import (
    BackendInterruptedError,
    BackendResponse,
    BackendTimeoutError,
    BackendUnavailableError,
    SimulationBackend,
)
from policyengine_simulation_entry.schemas import (
    BackendTelemetryAttributes,
    BackendTelemetryPayload,
    RequestIdentifiers,
)

if TYPE_CHECKING:
    from fastapi import Request
    from policyengine_observability import ObservabilityRuntime

    from policyengine_simulation_entry.config import Settings

# Moved out of app.py; this code still logs under that module's name.
logger = logging.getLogger("policyengine_simulation_entry.app")

BACKEND_RESPONSE_HEADER = {
    "X-PolicyEngine-Simulation-Backend": "old_gateway",
}
_json_object_adapter = TypeAdapter(JsonObject)
type ResponseIdentifier = Literal["job_id", "batch_job_id"]


def model_json(model: BaseModel) -> JsonObject:
    """Return a request model as the JSON object the backends receive."""
    payload = model.model_dump(mode="json", by_alias=True, exclude_none=True)
    selection = getattr(model, "spm", None)
    if selection is not None:
        # An explicit null information date clears a bundle cutoff. Preserve
        # that distinction while leaving omitted request fields omitted.
        payload["spm"] = selection.model_dump(mode="json", exclude_unset=True)
    return _json_object_adapter.validate_python(payload)


def _response(result: BackendResponse) -> Response:
    headers = {
        **result.headers,
        **BACKEND_RESPONSE_HEADER,
    }
    return Response(
        content=result.content,
        status_code=result.status_code,
        headers=headers,
    )


def route_template(request: Request) -> str:
    """Return the matched route's path template, or the request path."""
    return getattr(request.scope.get("route"), "path", request.url.path)


def request_identifiers(request: Request) -> dict[str, str]:
    """Return the job and batch IDs in the request's path, as log fields."""
    identifiers: dict[str, str] = {}
    job_id = request.path_params.get("job_id")
    batch_job_id = request.path_params.get("batch_job_id")
    if isinstance(job_id, str):
        identifiers["job_id"] = job_id
    if isinstance(batch_job_id, str):
        identifiers["batch_job_id"] = batch_job_id
    return identifiers


@dataclass(frozen=True)
class BackendCall:
    """One request a route forwards to the old gateway, and what its event records.

    ``identifiers`` come from the route's path; ``response_identifier_key``
    names the response field to copy into the backend response event.
    """

    method: str
    path: str
    body: JsonObject | None = None
    identifiers: RequestIdentifiers | None = None
    response_identifier_key: ResponseIdentifier | None = None


class _BackendFailure(NamedTuple):
    """The event and sanitized response for an old-gateway call that failed."""

    event_name: str
    status_code: int
    detail: str


class _ReadAttempts(NamedTuple):
    """The attempts of one old-gateway read, and the status its caller got.

    ``interrupted_attempts`` counts the attempts Modal answered for a stopped
    gateway container.
    """

    attempts: int
    interrupted_attempts: int
    status_code: int


_BACKEND_TIMEOUT = _BackendFailure(
    "simulation_entry_backend_timeout", 504, "Simulation backend timed out."
)
_BACKEND_UNAVAILABLE = _BackendFailure(
    "simulation_entry_backend_unavailable", 503, "Simulation backend is unavailable."
)
_BACKEND_INTERRUPTED = _BackendFailure(
    "simulation_entry_backend_interrupted",
    503,
    "Simulation backend stopped before it answered.",
)


def _backend_observability_id(headers: dict[str, str]) -> str | None:
    """Return the backend's normalized observability ID header, if it sent one."""
    return next(
        (
            normalize_observability_id(value)
            for key, value in headers.items()
            if key.lower() == OBSERVABILITY_ID_HEADER.lower()
        ),
        None,
    )


def set_observability_header(response: Response, observability_id: str | None) -> None:
    """Return ``observability_id`` on the response, or drop any stale header."""
    if observability_id is not None:
        response.headers[OBSERVABILITY_ID_HEADER] = observability_id
    elif OBSERVABILITY_ID_HEADER in response.headers:
        del response.headers[OBSERVABILITY_ID_HEADER]


def _add_response_telemetry(
    attributes: BackendTelemetryAttributes,
    content: bytes,
    response_identifier_key: ResponseIdentifier | None,
) -> None:
    """Add the job state and requested identifier from a JSON backend response."""
    try:
        response_payload = BackendTelemetryPayload.model_validate_json(content)
    except ValidationError:
        response_payload = None
    job_state = response_payload.status if response_payload is not None else None
    if job_state is not None:
        attributes["job_state"] = job_state
    response_identifier = (
        getattr(response_payload, response_identifier_key)
        if response_payload is not None and response_identifier_key
        else None
    )
    if response_identifier_key and response_identifier is not None:
        attributes[response_identifier_key] = response_identifier


class SimulationDatabaseConnection(Protocol):
    """The simulation service's database, as the routes use it.

    The real implementation is ``SimulationDatabase``; tests inject fakes.
    """

    async def missing_privileges(self) -> list[str]:
        """Return each table and column privilege the service needs and lacks."""
        ...

    def dispose(self) -> None:
        """Close every pooled connection."""
        ...


class EntryRuntime:
    """The settings, telemetry runtime and backends the entry routes share."""

    def __init__(
        self,
        *,
        settings: Settings,
        runtime: ObservabilityRuntime,
        backend: SimulationBackend,
        database: SimulationDatabaseConnection | None,
    ) -> None:
        """Keep the dependencies that ``create_app`` resolved."""
        self.settings = settings
        self.runtime = runtime
        self.backend = backend
        self.database = database

    def bind_observability_id(self, request: Request, value: object) -> str | None:
        """Bind a normalized observability ID to the request and telemetry context."""
        observability_id = normalize_observability_id(value)
        request.state.observability_id = observability_id
        if observability_id is not None:
            # Telemetry is non-fatal.
            with contextlib.suppress(Exception):
                self.runtime.set_context(observability_id=observability_id)
        return observability_id

    def start_workflow_observability(self, request: Request) -> str:
        """Bind the caller's observability ID, or a new one, to a workflow request."""
        observability_id = resolve_observability_id(
            getattr(request.state, "incoming_observability_id", None)
        )
        self.bind_observability_id(request, observability_id)
        return observability_id

    def adopt_backend_observability_id(
        self,
        request: Request,
        headers: dict[str, str],
    ) -> str | None:
        """Keep the entry's observability ID, else adopt the backend's."""
        current = normalize_observability_id(request.state.observability_id)
        downstream = _backend_observability_id(headers)
        if current is not None and downstream is not None and current != downstream:
            # Telemetry is non-fatal.
            with contextlib.suppress(Exception):
                self.runtime.event(
                    "simulation_entry_observability_id_mismatch",
                    attributes={
                        "backend": "old_gateway",
                        "reason": "downstream_identifier_differed",
                    },
                )
            return current
        return self.bind_observability_id(request, current or downstream)

    async def forward(self, request: Request, call: BackendCall) -> Response:
        """Forward ``call`` to the old gateway and relay its response.

        Timeouts become sanitized 504 responses. An unavailable gateway, and a
        read whose gateway container stopped before every attempt answered,
        become sanitized 503 responses. Every outcome is reported as a telemetry
        event, and a read the backend sent again also as a WARNING event.
        """
        backend_started = time.monotonic()
        route = route_template(request)
        event_identifiers: RequestIdentifiers = call.identifiers or {}
        # Telemetry is non-fatal.
        with contextlib.suppress(Exception):
            self.runtime.set_context(backend="old_gateway", **event_identifiers)
        try:
            result = await self.backend.request(
                call.method,
                call.path,
                json_body=call.body,
                request_id=request.state.request_id,
                observability_id=request.state.observability_id,
            )
            observability_id = self.adopt_backend_observability_id(
                request,
                result.headers,
            )
            attributes: BackendTelemetryAttributes = {
                "request_id": request.state.request_id,
                "route": route,
                "method": call.method,
                "status_code": result.status_code,
                "elapsed_ms": round(
                    (time.monotonic() - backend_started) * 1000,
                    2,
                ),
                **event_identifiers,
            }
            _add_response_telemetry(
                attributes, result.content, call.response_identifier_key
            )
            self.runtime.event(
                "simulation_entry_backend_response",
                attributes=attributes,
            )
            self._report_retried_read(
                request,
                route=route,
                identifiers=event_identifiers,
                read=_ReadAttempts(
                    attempts=result.interrupted_attempts + 1,
                    interrupted_attempts=result.interrupted_attempts,
                    status_code=result.status_code,
                ),
            )
            response = _response(result)
            set_observability_header(response, observability_id)
        except BackendTimeoutError as error:
            return self._backend_failure_response(
                request,
                _BACKEND_TIMEOUT,
                route=route,
                identifiers=event_identifiers,
                error=error,
            )
        except BackendInterruptedError as error:
            return self._backend_failure_response(
                request,
                _BACKEND_INTERRUPTED,
                route=route,
                identifiers=event_identifiers,
                error=error,
            )
        except BackendUnavailableError as error:
            return self._backend_failure_response(
                request,
                _BACKEND_UNAVAILABLE,
                route=route,
                identifiers=event_identifiers,
                error=error,
            )
        else:
            return response

    def _report_retried_read(
        self,
        request: Request,
        *,
        route: str,
        identifiers: RequestIdentifiers,
        read: _ReadAttempts,
    ) -> None:
        """Record, at WARNING, a read the backend sent again.

        The backend sends a read again when Modal answers it for a stopped
        gateway container. Nothing is recorded for a read sent once. The event
        keeps the rate of gateway preemptions visible once a later attempt's
        answer is relayed and the request itself is no longer recorded as an
        error.
        """
        if read.attempts <= 1:
            return
        self.runtime.event(
            "simulation_entry_backend_read_retried",
            severity="WARNING",
            attributes={
                "request_id": request.state.request_id,
                "route": route,
                **read._asdict(),
                **identifiers,
            },
        )

    def _backend_failure_response(
        self,
        request: Request,
        failure: _BackendFailure,
        *,
        route: str,
        identifiers: RequestIdentifiers,
        error: BackendTimeoutError | BackendUnavailableError,
    ) -> JSONResponse:
        """Report a failed old-gateway call and return its sanitized response."""
        self.runtime.event(
            failure.event_name,
            attributes={
                "request_id": request.state.request_id,
                "route": route,
                **identifiers,
            },
        )
        self._report_retried_read(
            request,
            route=route,
            identifiers=identifiers,
            read=_ReadAttempts(
                # Modal answered every attempt of an interrupted read; any other
                # failure ended the attempt after the last one Modal answered.
                attempts=error.interrupted_attempts
                + (0 if isinstance(error, BackendInterruptedError) else 1),
                interrupted_attempts=error.interrupted_attempts,
                status_code=failure.status_code,
            ),
        )
        return JSONResponse(
            status_code=failure.status_code,
            content={"detail": failure.detail},
            headers={
                "Retry-After": "10",
                **BACKEND_RESPONSE_HEADER,
            },
        )
