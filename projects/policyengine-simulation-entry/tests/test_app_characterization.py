"""Characterization tests for entry app branches the route tests leave uncovered."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import override
from unittest.mock import Mock

import pytest
from conftest import FakeBackend, make_settings
from fastapi.testclient import TestClient
from policyengine_observability import REQUEST_ID_HEADER
from policyengine_simulation_entry.app import create_app
from policyengine_simulation_entry.backend import BackendResponse
from policyengine_simulation_observability.identifiers import OBSERVABILITY_ID_HEADER

ENTRY_OBSERVABILITY_ID = "00000000-0000-4000-8000-000000000001"
BACKEND_OBSERVABILITY_ID = "00000000-0000-4000-8000-000000000099"
BUDGET_WINDOW_BODY = {
    "country": "us",
    "region": "us",
    "scope": "macro",
    "reform": {},
    "start_year": "2026",
    "window_size": 1,
}


def _backend_response(
    content: bytes, headers: dict[str, str] | None = None
) -> BackendResponse:
    return BackendResponse(
        status_code=200,
        content=content,
        headers={"content-type": "application/json", **(headers or {})},
    )


def _event_attributes(event: Mock, name: str) -> list[dict]:
    return [
        call.kwargs["attributes"]
        for call in event.call_args_list
        if call.args == (name,)
    ]


@pytest.fixture
def recorded_events(client, monkeypatch) -> Mock:
    runtime = client.app.state.policyengine_observability
    event = Mock(wraps=runtime.event)
    monkeypatch.setattr(runtime, "event", event)
    return event


@dataclass(frozen=True)
class ForwardedCase:
    method: str
    path: str
    route: str
    content: bytes
    expected: dict[str, object]
    body: dict | None = None


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            ForwardedCase(
                "POST",
                "/simulate/economy/comparison",
                "/simulate/economy/comparison",
                b'{"status": "submitted", "job_id": "fc-1"}',
                {"job_state": "submitted", "job_id": "fc-1"},
                body={"country": "us", "scope": "macro", "reform": {}},
            ),
            id="submission-records-job-id",
        ),
        pytest.param(
            ForwardedCase(
                "POST",
                "/simulate/economy/budget-window",
                "/simulate/economy/budget-window",
                b'{"status": "submitted", "batch_job_id": "batch-1"}',
                {"job_state": "submitted", "batch_job_id": "batch-1"},
                body=BUDGET_WINDOW_BODY,
            ),
            id="batch-records-batch-id",
        ),
        pytest.param(
            ForwardedCase(
                "POST",
                "/simulate/economy/comparison",
                "/simulate/economy/comparison",
                b'{"job_id": "fc-1"}',
                {"job_id": "fc-1"},
                body={"country": "us", "scope": "macro", "reform": {}},
            ),
            id="submission-without-status",
        ),
        pytest.param(
            ForwardedCase("GET", "/jobs/fc-1", "/jobs/{job_id}", b"not json", {}),
            id="unparsed-poll",
        ),
        pytest.param(
            ForwardedCase(
                "GET",
                "/budget-window-jobs/batch-1",
                "/budget-window-jobs/{batch_job_id}",
                b'{"status": "running", "batch_job_id": "ignored"}',
                {"job_state": "running"},
            ),
            id="batch-poll-records-path-id",
        ),
        pytest.param(
            ForwardedCase("GET", "/versions", "/versions", b"[]", {}),
            id="unparsed-versions",
        ),
    ],
)
def test_backend_response_event_records_every_attribute(
    recorded_events, client, backend, case
):
    backend.responses[(case.method, case.path)] = _backend_response(case.content)

    result = client.request(
        case.method,
        case.path,
        json=case.body,
        headers={REQUEST_ID_HEADER: "request-1"},
    )

    assert result.status_code == 200
    [attributes] = _event_attributes(
        recorded_events, "simulation_entry_backend_response"
    )
    elapsed_ms = attributes.pop("elapsed_ms")
    assert isinstance(elapsed_ms, float)
    assert elapsed_ms >= 0
    identifiers = {
        key: case.path.rsplit("/", 1)[1]
        for key in ("job_id", "batch_job_id")
        if f"{{{key}}}" in case.route
    }
    assert list(attributes.items()) == list(
        {
            "request_id": "request-1",
            "route": case.route,
            "method": case.method,
            "status_code": 200,
            **identifiers,
            **case.expected,
        }.items()
    )


def test_invalid_backend_observability_header_is_dropped(client, backend):
    backend.responses[("GET", "/versions")] = _backend_response(
        b"{}", {OBSERVABILITY_ID_HEADER: "not-an-identifier"}
    )

    result = client.get("/versions")

    assert result.status_code == 200
    assert OBSERVABILITY_ID_HEADER not in result.headers


def test_non_workflow_route_adopts_the_backend_observability_id(client, backend):
    backend.responses[("GET", "/versions")] = _backend_response(
        b"{}", {OBSERVABILITY_ID_HEADER: BACKEND_OBSERVABILITY_ID}
    )

    result = client.get("/versions")

    assert result.headers[OBSERVABILITY_ID_HEADER] == BACKEND_OBSERVABILITY_ID


def test_telemetry_failures_never_change_responses(client, backend, monkeypatch):
    runtime = client.app.state.policyengine_observability

    def failing_set_context(**_attributes):
        msg = "context unavailable"
        raise RuntimeError(msg)

    def failing_mismatch_event(name, **_kwargs):
        if name == "simulation_entry_observability_id_mismatch":
            msg = "event unavailable"
            raise RuntimeError(msg)

    monkeypatch.setattr(runtime, "set_context", failing_set_context)
    monkeypatch.setattr(runtime, "event", failing_mismatch_event)
    backend.responses[("POST", "/simulate/economy/comparison")] = _backend_response(
        b'{"status": "submitted", "job_id": "fc-1"}',
        {OBSERVABILITY_ID_HEADER: BACKEND_OBSERVABILITY_ID},
    )

    result = client.post(
        "/simulate/economy/comparison",
        json={"country": "us", "scope": "macro", "reform": {}},
        headers={OBSERVABILITY_ID_HEADER: ENTRY_OBSERVABILITY_ID},
    )

    assert result.status_code == 200
    assert result.json() == {"status": "submitted", "job_id": "fc-1"}
    assert result.headers[OBSERVABILITY_ID_HEADER] == ENTRY_OBSERVABILITY_ID


def test_observability_id_mismatch_is_reported_without_identifiers(
    recorded_events, client, backend
):
    backend.responses[("POST", "/simulate/economy/comparison")] = _backend_response(
        b"{}", {OBSERVABILITY_ID_HEADER: BACKEND_OBSERVABILITY_ID}
    )

    client.post(
        "/simulate/economy/comparison",
        json={"country": "us", "scope": "macro", "reform": {}},
        headers={OBSERVABILITY_ID_HEADER: ENTRY_OBSERVABILITY_ID},
    )

    assert _event_attributes(
        recorded_events, "simulation_entry_observability_id_mismatch"
    ) == [{"backend": "old_gateway", "reason": "downstream_identifier_differed"}]


def test_unhandled_failures_log_the_batch_identifier(caplog):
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

    with caplog.at_level(logging.INFO), TestClient(app) as client:
        result = client.get(
            "/budget-window-jobs/batch-1", headers={REQUEST_ID_HEADER: "request-500"}
        )

    assert result.status_code == 500
    record = next(
        item
        for item in caplog.records
        if item.getMessage() == "simulation_entry_unhandled_request"
    )
    assert record.request_id == "request-500"
    assert record.method == "GET"
    assert record.path == "/budget-window-jobs/{batch_job_id}"
    assert record.batch_job_id == "batch-1"
    assert not hasattr(record, "job_id")
