import json
import time
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path

import httpx
import pytest
from policyengine_api_simulation_client import AuthenticatedClient, Client
from policyengine_api_simulation_client.models import (
    BudgetWindowBatchRequest,
    BudgetWindowBatchStatusResponse,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import endpoint_calls
from .polling import poll_retry_delay_seconds

BUDGET_WINDOW_YEARS = ["2026", "2027"]
BUDGET_WINDOW_REFORM = {
    "gov.irs.credits.ctc.refundable.fully_refundable": {"2023-01-01.2100-12-31": True}
}
BUDGET_WINDOW_REGION = "state/ut"
BUDGET_WINDOW_MAX_PARALLEL = 2
# simulation-run-integ-tests.sh runs the beta suite with pytest-xdist and
# --dist loadgroup, which runs all tests of one xdist_group on one worker.
SHORT_TESTS_XDIST_GROUP = "short_tests"
_SIMULATION_TESTS_DIRECTORY = Path(__file__).parent


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Put every test here without ``beta_only`` in one xdist group.

    Each ``beta_only`` test submits a calculation and waits minutes for it, and
    stays a work unit of its own; the other tests take seconds. With one worker
    per unit, every calculation starts at once on its own worker. This runs
    first because pytest-xdist reads the groups in its own
    ``pytest_collection_modifyitems``. Without ``--dist loadgroup`` the group
    changes nothing.
    """
    for item in items:
        if (
            item.path.is_relative_to(_SIMULATION_TESTS_DIRECTORY)
            and item.get_closest_marker("beta_only") is None
        ):
            item.add_marker(pytest.mark.xdist_group(SHORT_TESTS_XDIST_GROUP))


class Settings(BaseSettings):
    base_url: str = "http://localhost:8082"
    access_token: str | None = None
    gateway_auth_required: bool = False
    # How long a test waits for a calculation to finish, and for each HTTP
    # request. 65 minutes is five minutes longer than the 3,600-second limit
    # of SimulationWorker in
    # projects/policyengine-simulation-executor/src/modal/app.py, so a /jobs
    # calculation that runs to that limit normally fails as the worker
    # reports it, not because the test stopped waiting. The limit counts only
    # the worker's execution: a worker that spends more than five minutes
    # queueing and starting up can still outlast the wait. A UK local-area
    # breakdown takes over 25 minutes on policyengine-uk 3.12.3.
    timeout_in_millis: int = 3_900_000
    poll_interval_seconds: float = 5.0
    us_model_version: str = "1.690.7"
    uk_model_version: str = "2.88.14"

    model_config = SettingsConfigDict(
        env_prefix="simulation_integ_test_",
        env_ignore_empty=True,
    )


settings = Settings()


@pytest.fixture
def client() -> Client | AuthenticatedClient:
    """Create HTTP client for simulation API."""
    timeout = httpx.Timeout(timeout=settings.timeout_in_millis / 1000)
    if settings.access_token:
        return AuthenticatedClient(
            base_url=settings.base_url, token=settings.access_token, timeout=timeout
        )
    return Client(base_url=settings.base_url, timeout=timeout)


@pytest.fixture
def us_model_version() -> str:
    """Return the US model version for testing specific version scenarios."""
    return settings.us_model_version


@pytest.fixture
def uk_model_version() -> str:
    """Return the UK model version for testing specific version scenarios."""
    return settings.uk_model_version


@pytest.fixture
def poll_interval() -> float:
    """Return poll interval in seconds."""
    return settings.poll_interval_seconds


@pytest.fixture
def max_wait_seconds() -> float:
    """Return max wait time in seconds."""
    return settings.timeout_in_millis / 1000


def _decode_response_content(content: bytes) -> str:
    try:
        return json.dumps(json.loads(content), sort_keys=True)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return content.decode("utf-8", errors="replace")


def _poll_budget_window_batch(
    *,
    client: Client | AuthenticatedClient,
    batch_job_id: str,
    max_wait_seconds: float,
    poll_interval: float,
) -> BudgetWindowBatchStatusResponse:
    deadline = time.monotonic() + max_wait_seconds
    last_status_code: HTTPStatus | None = None
    last_content = b""

    while time.monotonic() < deadline:
        response = endpoint_calls.budget_window_status(client, batch_job_id)
        last_status_code = response.status_code
        last_content = response.content

        if response.status_code == HTTPStatus.OK:
            assert isinstance(response.parsed, BudgetWindowBatchStatusResponse), (
                f"Unexpected response type: {type(response.parsed)}"
            )
            assert response.parsed.status == "complete", (
                f"Unexpected budget-window status: {response.parsed}"
            )
            return response.parsed

        if response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR:
            msg = (
                "Budget-window batch failed: "
                f"{_decode_response_content(response.content)}"
            )
            raise AssertionError(msg)

        delay_seconds = poll_retry_delay_seconds(
            response.status_code,
            response.headers,
            fallback_seconds=poll_interval,
        )
        if delay_seconds is not None:
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                break
            time.sleep(min(delay_seconds, remaining_seconds))
            continue

        msg = (
            "Unexpected budget-window poll status "
            f"{response.status_code}: {_decode_response_content(response.content)}"
        )
        raise AssertionError(msg)

    msg = (
        f"Budget-window batch {batch_job_id} did not complete within "
        f"{max_wait_seconds}s; last response was "
        f"{last_status_code}: {_decode_response_content(last_content)}"
    )
    raise TimeoutError(msg)


@pytest.fixture
def budget_window_years() -> list[str]:
    """Return the annual rows expected from the staging budget-window smoke run."""
    return list(BUDGET_WINDOW_YEARS)


@pytest.fixture
def budget_window_request(us_model_version: str) -> BudgetWindowBatchRequest:
    """Build the standard staging budget-window smoke request."""
    return BudgetWindowBatchRequest.from_dict(
        {
            "country": "us",
            "version": us_model_version,
            "region": BUDGET_WINDOW_REGION,
            "scope": "macro",
            "reform": BUDGET_WINDOW_REFORM,
            "start_year": BUDGET_WINDOW_YEARS[0],
            "window_size": len(BUDGET_WINDOW_YEARS),
            "max_parallel": BUDGET_WINDOW_MAX_PARALLEL,
        }
    )


@dataclass(frozen=True)
class BudgetWindowSmokeCase:
    """The staging budget-window smoke request and what its result must show."""

    request: BudgetWindowBatchRequest
    years: list[str]
    model_version: str


@pytest.fixture
def budget_window_smoke_case(
    budget_window_request: BudgetWindowBatchRequest,
    budget_window_years: list[str],
    us_model_version: str,
) -> BudgetWindowSmokeCase:
    """Group the smoke request with its expected years and model version."""
    return BudgetWindowSmokeCase(
        request=budget_window_request,
        years=budget_window_years,
        model_version=us_model_version,
    )


@pytest.fixture
def decode_response_content():
    """Return a compact formatter for non-OK HTTP response payloads."""
    return _decode_response_content


@pytest.fixture
def submit_budget_window_batch(client: Client | AuthenticatedClient):
    """Submit a budget-window batch through the generated client."""

    def submit(request: BudgetWindowBatchRequest):
        return endpoint_calls.submit_budget_window(client, request)

    return submit


@pytest.fixture
def poll_budget_window_batch(
    client: Client | AuthenticatedClient,
    max_wait_seconds: float,
    poll_interval: float,
):
    """Poll a budget-window batch through the generated client."""

    def poll(batch_job_id: str) -> BudgetWindowBatchStatusResponse:
        return _poll_budget_window_batch(
            client=client,
            batch_job_id=batch_job_id,
            max_wait_seconds=max_wait_seconds,
            poll_interval=poll_interval,
        )

    return poll
