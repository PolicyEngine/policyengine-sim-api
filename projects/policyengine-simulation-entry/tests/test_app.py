from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, override
from unittest.mock import Mock
from uuid import UUID

import httpx
import pytest
from conftest import (
    MODAL_STOPPED_CONTAINER_REPLY,
    RUNNING_JOB_REPLY,
    FakeBackend,
    GatewayReply,
    RecordedWaits,
    gateway_transport_replying_in_turn,
    make_settings,
)
from policyengine_observability import REQUEST_ID_HEADER
from policyengine_simulation_entry import entry_runtime
from policyengine_simulation_entry.app import create_app
from policyengine_simulation_entry.backend import (
    BackendResponse,
    BackendTimeoutError,
    BackendUnavailableError,
    InterruptedReadRetry,
    OldGatewayBackend,
)
from policyengine_simulation_observability.identifiers import OBSERVABILITY_ID_HEADER

if TYPE_CHECKING:
    from policyengine_simulation_contract.json_types import JsonObject


def response(
    status: int,
    payload: JsonObject,
    *,
    headers: dict[str, str] | None = None,
) -> BackendResponse:
    return BackendResponse(
        status_code=status,
        content=json.dumps(payload).encode(),
        headers={
            "content-type": "application/json",
            "retry-after": "3",
            **(headers or {}),
        },
    )


def test_health_is_local_and_compatible(client, backend):
    result = client.get(
        "/health",
        headers={OBSERVABILITY_ID_HEADER: "00000000-0000-4000-8000-000000000001"},
    )

    assert result.status_code == 200
    assert result.json() == {"status": "healthy"}
    assert (
        result.headers["x-policyengine-simulation-revision"]
        == "simulation-entry-test-revision"
    )
    assert backend.requests == []
    assert OBSERVABILITY_ID_HEADER not in result.headers


def test_readiness_tracks_backend(client, backend):
    assert client.get("/ready").json() == {"status": "ready"}

    backend.is_ready = False
    result = client.get("/ready")

    assert result.status_code == 503
    assert result.json() == {"status": "not_ready"}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/internal/stage12/reports"),
        ("get", "/internal/stage12/reports/00000000-0000-0000-0000-000000000001"),
    ],
    ids=["start", "read"],
)
def test_no_route_starts_or_reads_a_comparison(client, backend, method, path):
    """The routes of the deleted comparison of API v1 results answer 404."""
    body = {"json": {"country": "us", "scope": "macro", "reform": {}}}
    result = getattr(client, method)(path, **(body if method == "post" else {}))

    assert result.status_code == 404
    assert backend.requests == []


def test_the_app_and_its_runtime_take_no_comparison_backend():
    import inspect

    from policyengine_simulation_entry.entry_runtime import EntryRuntime

    assert "comparison_backend" not in inspect.signature(create_app).parameters
    assert "comparison" not in inspect.signature(EntryRuntime).parameters
    assert not hasattr(EntryRuntime, "dispatch_comparison_run")


def test_a_requests_log_fields_name_only_its_job_or_batch():
    from starlette.requests import Request

    request = Request(
        {
            "type": "http",
            "path_params": {
                "job_id": "job-1",
                "batch_job_id": "batch-1",
                "evaluation_id": "00000000-0000-0000-0000-000000000001",
            },
        }
    )

    assert entry_runtime.request_identifiers(request) == {
        "job_id": "job-1",
        "batch_job_id": "batch-1",
    }


def test_comparison_submission_preserves_upstream_response(client, backend):
    payload = {
        "job_id": "fc-123",
        "status": "submitted",
        "poll_url": "/jobs/fc-123",
        "country": "us",
        "version": "1.0.0",
        "resolved_app_name": "worker",
        "policyengine_bundle": {"model_version": "1.0.0"},
    }
    backend.responses[("POST", "/simulate/economy/comparison")] = response(
        202,
        payload,
    )

    result = client.post(
        "/simulate/economy/comparison",
        json={"country": "us", "scope": "macro", "reform": {}},
    )

    assert result.status_code == 202
    assert result.json() == payload
    assert result.headers["x-policyengine-simulation-backend"] == "old_gateway"
    assert backend.requests[-1].path == "/simulate/economy/comparison"
    observability_id = result.headers[OBSERVABILITY_ID_HEADER]
    assert str(UUID(observability_id)) == observability_id
    assert backend.requests[-1].observability_id == observability_id


def test_submission_keeps_entry_identifier_when_backend_returns_another(
    client,
    backend,
):
    entry_observability_id = "00000000-0000-4000-8000-000000000001"
    backend.responses[("POST", "/simulate/economy/comparison")] = response(
        202,
        {"status": "submitted", "job_id": "fc-123"},
        headers={OBSERVABILITY_ID_HEADER: "00000000-0000-4000-8000-000000000099"},
    )

    result = client.post(
        "/simulate/economy/comparison",
        json={"country": "us", "scope": "macro", "reform": {}},
        headers={OBSERVABILITY_ID_HEADER: entry_observability_id},
    )

    assert result.status_code == 202
    assert result.headers[OBSERVABILITY_ID_HEADER] == entry_observability_id
    assert backend.requests[-1].observability_id == entry_observability_id


def test_job_status_preserves_id_and_status(client, backend):
    observability_id = "00000000-0000-4000-8000-000000000001"
    backend.responses[("GET", "/jobs/fc-123")] = response(
        202,
        {"status": "running"},
        headers={OBSERVABILITY_ID_HEADER: observability_id},
    )

    result = client.get(
        "/jobs/fc-123",
        headers={OBSERVABILITY_ID_HEADER: "00000000-0000-4000-8000-000000000099"},
    )

    assert result.status_code == 202
    assert result.json() == {"status": "running"}
    assert result.headers[OBSERVABILITY_ID_HEADER] == observability_id
    assert backend.requests[-1].path == "/jobs/fc-123"
    assert backend.requests[-1].observability_id is None


def test_job_status_passes_the_runtime_estimate_fields_through(client, backend):
    running_body = {
        "status": "running",
        "stage": "simulating",
        "progress": 10,
        "progress_max": 94,
        "expected_duration_seconds": 600.0,
        "expected_duration_p90_seconds": 900.0,
        "stage_expected_seconds": 510.0,
        "elapsed_seconds": 180.0,
        "stage_elapsed_seconds": 120.0,
        "estimate_sample_count": 400,
    }
    backend.responses[("GET", "/jobs/fc-123")] = response(202, running_body)

    result = client.get("/jobs/fc-123")

    assert result.status_code == 202
    assert result.json() == running_body


def test_job_status_records_structured_backend_telemetry(
    client,
    backend,
    monkeypatch,
):
    runtime = client.app.state.policyengine_observability
    event = Mock(wraps=runtime.event)
    monkeypatch.setattr(runtime, "event", event)
    backend.responses[("GET", "/jobs/fc-123")] = response(
        202,
        {"status": "running", "job_id": "must-not-be-recorded"},
    )

    client.get("/jobs/fc-123")

    call = next(
        item
        for item in event.call_args_list
        if item.args == ("simulation_entry_backend_response",)
    )
    name = call.args[0]
    attributes = call.kwargs["attributes"]
    assert name == "simulation_entry_backend_response"
    assert attributes["job_state"] == "running"
    assert attributes["status_code"] == 202
    assert attributes["route"] == "/jobs/{job_id}"
    assert attributes["job_id"] == "fc-123"


def test_budget_window_routes_use_original_batch_id(client, backend):
    backend.responses[("POST", "/simulate/economy/budget-window")] = response(
        202,
        {
            "batch_job_id": "batch-123",
            "status": "submitted",
            "poll_url": "/budget-window-jobs/batch-123",
        },
    )
    backend.responses[("GET", "/budget-window-jobs/batch-123")] = response(
        200,
        {"status": "complete", "completed_years": ["2026"]},
    )

    submitted = client.post(
        "/simulate/economy/budget-window",
        json={
            "country": "us",
            "region": "us",
            "scope": "macro",
            "reform": {},
            "start_year": "2026",
            "window_size": 1,
        },
    )
    polled = client.get("/budget-window-jobs/batch-123")

    assert submitted.status_code == 202
    assert submitted.json()["batch_job_id"] == "batch-123"
    assert polled.status_code == 200
    assert backend.requests[-1].path == "/budget-window-jobs/batch-123"


def test_country_versions_are_forwarded_to_the_old_gateway(client, backend):
    backend.responses[("GET", "/versions/us")] = response(
        200,
        {"latest": "1.2.3"},
    )

    assert client.get("/versions/us").json() == {"latest": "1.2.3"}
    assert [(sent.method, sent.path) for sent in backend.requests] == [
        ("GET", "/versions/us")
    ]


@pytest.mark.parametrize(
    "value",
    [-3, 0, 1, 2**70],
    ids=["negative", "zero", "one", "above-64-bits"],
)
def test_ping_is_answered_by_the_entrypoint_itself(client, backend, value):
    # The old gateway's /ping returns the request's value plus one; the
    # entrypoint gives that answer without calling the old gateway.
    result = client.post(
        "/ping",
        json={"value": value},
        headers={REQUEST_ID_HEADER: "ping-request"},
    )

    assert result.status_code == 200
    assert result.json() == {"incremented": value + 1}
    assert result.headers["content-type"] == "application/json"
    assert result.headers[REQUEST_ID_HEADER] == "ping-request"
    assert "x-policyengine-simulation-backend" not in result.headers
    assert backend.requests == []


def test_ping_answers_while_the_old_gateway_is_unavailable():
    class UnavailableBackend(FakeBackend):
        @override
        async def request(self, *args, **kwargs):
            msg = "old gateway unavailable"
            raise BackendUnavailableError(msg)

    app = create_app(
        settings=make_settings(),
        backend=UnavailableBackend(),
        auth_dependency=lambda: None,
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as test_client:
        result = test_client.post("/ping", json={"value": 41})

    assert result.status_code == 200
    assert result.json() == {"incremented": 42}


@pytest.mark.parametrize("body", [{}, {"value": "one"}, {"value": 1.5}])
def test_ping_rejects_a_missing_or_unconvertible_value(client, backend, body):
    # Pydantic's lax mode still converts "7", 3.0 and true to an integer, as
    # it did when the route forwarded the validated body.
    result = client.post("/ping", json=body)

    assert result.status_code == 422
    assert backend.requests == []


def test_request_id_is_propagated_logged_and_returned(
    client,
    backend,
):
    result = client.get(
        "/versions",
        headers={REQUEST_ID_HEADER: "request-123"},
    )

    assert result.headers[REQUEST_ID_HEADER] == "request-123"
    assert "x-request-id" not in result.headers
    assert backend.requests[-1].request_id == "request-123"


def test_non_workflow_routes_do_not_bind_incoming_observability_id(
    backend,
):
    app = create_app(
        settings=make_settings(),
        backend=backend,
        auth_dependency=lambda: None,
    )
    runtime = app.state.policyengine_observability

    @app.get("/_test/runtime-context")
    def runtime_context():
        return runtime.capture_context()

    from fastapi.testclient import TestClient

    observability_id = "00000000-0000-4000-8000-000000000001"
    with TestClient(app) as test_client:
        result = test_client.get(
            "/_test/runtime-context",
            headers={
                REQUEST_ID_HEADER: "request-123",
                OBSERVABILITY_ID_HEADER: observability_id,
            },
        )

    assert result.status_code == 200
    assert result.json()["request_id"] == "request-123"
    assert "observability_id" not in result.json()
    assert OBSERVABILITY_ID_HEADER not in result.headers


def test_x_request_id_is_not_an_alias(client, backend):
    result = client.get(
        "/versions",
        headers={"X-Request-ID": "must-not-be-used"},
    )

    request_id = result.headers[REQUEST_ID_HEADER]
    assert request_id
    assert request_id != "must-not-be-used"
    assert backend.requests[-1].request_id == request_id
    assert "x-request-id" not in result.headers


def test_entrypoint_uses_its_own_service_name(backend):
    app = create_app(
        settings=make_settings(),
        backend=backend,
        auth_dependency=lambda: None,
    )

    assert (
        app.state.policyengine_observability.config.service.name
        == "policyengine-simulation-entry"
    )


def test_request_validation_matches_shared_contract(client):
    result = client.post(
        "/simulate/economy/comparison",
        json={"country": "us", "unknown": True},
    )

    assert result.status_code == 422


def _uk_submission(**fields: object) -> dict:
    return {
        "country": "uk",
        "scope": "macro",
        "reform": {},
        "region": "uk",
        "include_cliffs": False,
        "time_period": "2026",
        **fields,
    }


def test_a_local_area_breakdown_is_forwarded_to_the_gateway(client, backend):
    result = client.post(
        "/simulate/economy/comparison",
        json=_uk_submission(breakdown="local_areas"),
    )

    assert result.status_code == 200
    assert backend.requests[-1].json_body["breakdown"] == "local_areas"


def test_a_breakdown_for_one_constituency_is_refused_before_the_gateway(
    client, backend
):
    result = client.post(
        "/simulate/economy/comparison",
        json=_uk_submission(region="constituency/E14001063", breakdown="local_areas"),
    )

    assert result.status_code == 422
    (error,) = result.json()["detail"]
    assert error["type"] == "value_error"
    assert "breakdown" in error["msg"]
    assert backend.requests == []


def test_a_national_submission_carries_no_breakdown(client, backend):
    result = client.post("/simulate/economy/comparison", json=_uk_submission())

    assert result.status_code == 200
    assert "breakdown" not in backend.requests[-1].json_body


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_detail"),
    [
        (
            BackendUnavailableError("unavailable"),
            503,
            "Simulation backend is unavailable.",
        ),
        (BackendTimeoutError("timed out"), 504, "Simulation backend timed out."),
    ],
)
def test_backend_failures_are_sanitized(error, expected_status, expected_detail):
    class FailingBackend(FakeBackend):
        @override
        async def request(self, *args, **kwargs):
            raise error

    app = create_app(
        settings=make_settings(),
        backend=FailingBackend(),
        auth_dependency=lambda: None,
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get(
            "/jobs/job-1",
            headers={REQUEST_ID_HEADER: "request-backend-failure"},
        )

    assert result.status_code == expected_status
    assert result.json() == {"detail": expected_detail}
    assert result.headers["retry-after"] == "10"
    assert result.headers["x-policyengine-simulation-backend"] == "old_gateway"
    assert result.headers[REQUEST_ID_HEADER] == "request-backend-failure"
    assert "x-request-id" not in result.headers


def test_unexpected_failure_preserves_correlation_headers_and_request_log(caplog):
    class FailingBackend(FakeBackend):
        @override
        async def request(self, *args, **kwargs):
            msg = "unexpected backend failure"
            raise RuntimeError(msg)

    app = create_app(
        settings=make_settings(),
        backend=FailingBackend(),
        auth_dependency=lambda: None,
    )

    from fastapi.testclient import TestClient

    with caplog.at_level(logging.INFO), TestClient(app) as client:
        result = client.get(
            "/jobs/job-1",
            headers={REQUEST_ID_HEADER: "request-500"},
        )

    assert result.status_code == 500
    assert result.text == "Internal Server Error"
    assert result.headers[REQUEST_ID_HEADER] == "request-500"
    assert "x-request-id" not in result.headers
    assert (
        result.headers["x-policyengine-simulation-revision"]
        == "simulation-entry-test-revision"
    )
    request_record = next(
        record
        for record in caplog.records
        if record.getMessage() == "simulation_entry_unhandled_request"
    )
    assert request_record.path == "/jobs/{job_id}"
    assert request_record.job_id == "job-1"


@pytest.mark.parametrize("status_code", [400, 404, 409, 500, 502])
def test_upstream_error_status_and_body_are_preserved(client, backend, status_code):
    backend.responses[("GET", "/jobs/job-1")] = response(
        status_code,
        {"detail": "upstream response"},
    )

    result = client.get(
        "/jobs/job-1",
        headers={REQUEST_ID_HEADER: "request-upstream-error"},
    )

    assert result.status_code == status_code
    assert result.json() == {"detail": "upstream response"}
    assert result.headers[REQUEST_ID_HEADER] == "request-upstream-error"
    assert "x-request-id" not in result.headers


def _app_with_gateway_replies(
    replies: list[GatewayReply | Exception],
    *,
    gateway_requests: list[httpx.Request] | None = None,
    interrupted_read_retry: InterruptedReadRetry | None = None,
):
    """Build the app on an old-gateway backend whose gateway gives ``replies``."""
    settings = make_settings()
    return create_app(
        settings=settings,
        backend=OldGatewayBackend(
            settings,
            transport=gateway_transport_replying_in_turn(
                replies, gateway_requests=gateway_requests
            ),
            interrupted_read_retry=interrupted_read_retry or RecordedWaits().retry(),
        ),
        auth_dependency=lambda: None,
    )


def _records(output: str) -> list[dict[str, Any]]:
    """Return the JSON records the observability runtime wrote to stdout."""
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _record_named(records: list[dict[str, Any]], event_name: str) -> dict[str, Any]:
    """Return the only record with ``event_name``."""
    named = [record for record in records if record.get("event.name") == event_name]
    assert len(named) == 1, [record.get("event.name") for record in records]
    return named[0]


STATUS_READS = pytest.mark.parametrize(
    ("path", "route", "identifier_key", "identifier"),
    [
        ("/jobs/fc-123", "/jobs/{job_id}", "job_id", "fc-123"),
        (
            "/budget-window-jobs/batch-123",
            "/budget-window-jobs/{batch_job_id}",
            "batch_job_id",
            "batch-123",
        ),
    ],
    ids=["job", "budget-window-batch"],
)


@STATUS_READS
def test_a_status_poll_modal_answers_once_for_a_stopped_gateway_gets_the_next_answer(
    capsys, path, route, identifier_key, identifier
):
    """PolicyEngine/policyengine-api#4216: Modal preempted the gateway in a job poll.

    The entry reads the status again and relays that answer, so the request's
    record is not an ERROR. A WARNING event still counts the preemption.
    """
    gateway_requests: list[httpx.Request] = []
    app = _app_with_gateway_replies(
        [MODAL_STOPPED_CONTAINER_REPLY, RUNNING_JOB_REPLY],
        gateway_requests=gateway_requests,
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get(path)

    assert result.status_code == 202
    assert result.json() == {"status": "running"}
    assert len(gateway_requests) == 2
    records = _records(capsys.readouterr().out)
    completed = _record_named(records, "request.completed")
    assert completed["http.response.status_code"] == 202
    assert completed["severity"] == "INFO"
    retried = _record_named(records, "simulation_entry_backend_read_retried")
    assert retried["severity"] == "WARNING"
    assert retried["attributes"]["route"] == route
    assert retried["attributes"][identifier_key] == identifier
    assert retried["attributes"]["attempts"] == 2
    assert retried["attributes"]["interrupted_attempts"] == 1
    assert retried["attributes"]["status_code"] == 202
    # The runtime's own startup reports, that tests configure no OTLP endpoint,
    # are ERROR records as well, and say nothing about this request.
    assert not [
        record
        for record in records
        if record["severity"] == "ERROR"
        and record.get("event.name") != "observability.internal_failure"
    ]


@STATUS_READS
def test_a_status_poll_modal_answers_for_a_stopped_gateway_is_retryable(
    capsys, path, route, identifier_key, identifier
):
    """Run 42894301943: Modal preempted the gateway while it answered a job poll.

    When Modal answers every attempt, the job's state is unknown rather than
    failed, so the poll is answered 503 with Retry-After, which the deployment
    checks' pollers wait on.
    """
    waits = RecordedWaits()
    app = _app_with_gateway_replies(
        [MODAL_STOPPED_CONTAINER_REPLY], interrupted_read_retry=waits.retry()
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get(path)

    assert result.status_code == 503
    assert result.headers["retry-after"] == "10"
    assert result.headers["x-policyengine-simulation-backend"] == "old_gateway"
    assert result.json() == {"detail": "Simulation backend stopped before it answered."}
    assert waits.seconds == [0.5, 1.0]
    records = _records(capsys.readouterr().out)
    # policyengine-observability records every response of 500 or above at
    # ERROR, so only a read a later attempt answers drops below it.
    assert _record_named(records, "request.completed")["severity"] == "ERROR"
    interrupted = _record_named(records, "simulation_entry_backend_interrupted")
    assert interrupted["attributes"]["route"] == route
    assert interrupted["attributes"][identifier_key] == identifier
    retried = _record_named(records, "simulation_entry_backend_read_retried")
    assert retried["severity"] == "WARNING"
    assert retried["attributes"][identifier_key] == identifier
    assert retried["attributes"]["attempts"] == 3
    assert retried["attributes"]["interrupted_attempts"] == 3
    assert retried["attributes"]["status_code"] == 503


def test_a_status_poll_modal_answers_too_late_to_read_again_records_no_retry(capsys):
    """A read not sent again, because no wait fits the window, isn't a retry."""
    gateway_requests: list[httpx.Request] = []
    app = _app_with_gateway_replies(
        [MODAL_STOPPED_CONTAINER_REPLY, RUNNING_JOB_REPLY],
        gateway_requests=gateway_requests,
        interrupted_read_retry=InterruptedReadRetry(
            window_seconds=0.1, sleep=RecordedWaits().sleep
        ),
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get("/jobs/fc-123")

    assert result.status_code == 503
    assert len(gateway_requests) == 1
    records = _records(capsys.readouterr().out)
    _record_named(records, "simulation_entry_backend_interrupted")
    assert not [
        record
        for record in records
        if record.get("event.name") == "simulation_entry_backend_read_retried"
    ]


@pytest.mark.parametrize(
    ("failure", "status_code"),
    [
        (httpx.ReadTimeout("gateway read"), 504),
        (httpx.ConnectError("gateway connection"), 503),
    ],
    ids=["timeout", "connection-failure"],
)
def test_a_status_poll_that_fails_after_modal_answered_records_the_retry(
    capsys, failure, status_code
):
    app = _app_with_gateway_replies([MODAL_STOPPED_CONTAINER_REPLY, failure])

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get("/jobs/fc-123")

    assert result.status_code == status_code
    retried = _record_named(
        _records(capsys.readouterr().out), "simulation_entry_backend_read_retried"
    )
    assert retried["severity"] == "WARNING"
    assert retried["attributes"]["job_id"] == "fc-123"
    assert retried["attributes"]["attempts"] == 2
    assert retried["attributes"]["interrupted_attempts"] == 1
    assert retried["attributes"]["status_code"] == status_code


def test_a_failed_job_poll_keeps_the_gateways_500(capsys):
    failed_job = {"status": "failed", "error": "Simulation failed"}
    gateway_requests: list[httpx.Request] = []
    app = _app_with_gateway_replies(
        [GatewayReply(500, json.dumps(failed_job).encode(), "application/json")],
        gateway_requests=gateway_requests,
    )

    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        result = client.get("/jobs/fc-123")

    assert result.status_code == 500
    assert result.json() == failed_job
    assert len(gateway_requests) == 1
    records = _records(capsys.readouterr().out)
    assert not [
        record
        for record in records
        if record.get("event.name") == "simulation_entry_backend_read_retried"
    ]


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/simulate/economy/comparison", {}),
        (
            "/simulate/economy/budget-window",
            {"region": "us", "start_year": "2026", "window_size": 2},
        ),
    ],
)
@pytest.mark.parametrize("date_fields", [{"as_of": None}, {}])
def test_submission_preserves_spm_field_presence(
    client, backend, path, extra, date_fields
):
    selection = {"geography_kind": "national", **date_fields}

    result = client.post(path, json={"country": "us", "spm": selection, **extra})

    assert result.status_code == 200
    forwarded = backend.requests[-1]
    assert forwarded.method == "POST"
    assert forwarded.path == path
    # Explicit null clears the downstream bundle cutoff; an omitted date inherits it.
    # Other omitted fields must remain absent so bundle defaults can fill them.
    assert forwarded.json_body["spm"] == selection
