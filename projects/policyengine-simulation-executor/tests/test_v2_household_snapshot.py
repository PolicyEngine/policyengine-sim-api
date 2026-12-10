"""What the household classes' snapshot hook does before Modal takes the snapshot.

``load_household_model_before_snapshot`` loads the country's household model,
and in a container Modal snapshots calculates the release validation's
household under current law for the current year. The stand-in tests replace
the model and the calculation; the last test uses the installed US and UK
models, and the US model takes about a minute to load once.
"""

from __future__ import annotations

import gc
import logging
import os
import socket
import sys
from datetime import UTC, datetime

import pytest
from environment_reads import SECRET_ENVIRONMENT_NAMES, EnvironmentReadRecorder
from policyengine_simulation_contract.household_execution import (
    HouseholdWorkerIdentity,
)
from policyengine_simulation_executor import household_calculation, household_validation
from src.modal import v2_household_snapshot

APPLICATION_NAME = "policyengine-simulation-v2-py-test"
SNAPSHOT_FLAG = "MODAL_ENABLE_SNAP_RESTORE"
SNAPSHOT_LOGGER = "src.modal.v2_household_snapshot"


class _Outcome:
    """A household calculation's outcome, as the household code returns it."""

    def __init__(self, status: str = "succeeded") -> None:
        self.status = status

    def model_dump(self, *, mode):
        assert mode == "json"
        return {"status": self.status}


class StandInHousehold:
    """Records what the hook loads, builds, calculates and checks."""

    def __init__(self) -> None:
        self.loaded: list[str] = []
        self.requests: list[tuple[str, int]] = []
        self.calculations: list[dict] = []
        self.checked: list[dict] = []
        self.load_error: Exception | None = None
        self.calculation_error: Exception | None = None
        self.check_error: Exception | None = None

    def load(self, country: str) -> object:
        self.loaded.append(country)
        if self.load_error is not None:
            raise self.load_error
        return object()

    def request(self, country: str, *, year: int) -> dict:
        self.requests.append((country, year))
        return {"country": country, "year": year}

    def calculate(self, request, **keywords) -> _Outcome:
        self.calculations.append({"request": request, **keywords})
        if self.calculation_error is not None:
            raise self.calculation_error
        return _Outcome()

    def check(self, outcome, *, request, worker) -> float:
        self.checked.append({"outcome": outcome, "request": request, "worker": worker})
        if self.check_error is not None:
            raise self.check_error
        return 25_000.0


@pytest.fixture
def stand_in(monkeypatch) -> StandInHousehold:
    household = StandInHousehold()
    monkeypatch.setattr(
        household_calculation, "load_country_household_model", household.load
    )
    monkeypatch.setattr(
        household_calculation, "calculate_household", household.calculate
    )
    monkeypatch.setattr(
        household_validation, "household_validation_request", household.request
    )
    monkeypatch.setattr(
        household_validation, "check_household_validation", household.check
    )
    monkeypatch.delenv(SNAPSHOT_FLAG, raising=False)
    return household


@pytest.mark.parametrize("country", ["us", "uk"])
def test_the_household_model_is_loaded_in_every_container_the_hook_runs_in(
    stand_in, country
) -> None:
    v2_household_snapshot.load_household_model_before_snapshot(
        country, application_name=APPLICATION_NAME
    )

    assert stand_in.loaded == [country]
    # Modal takes no snapshot here, so a calculation would only delay the
    # container's first call.
    assert stand_in.calculations == []


@pytest.mark.parametrize("country", ["us", "uk"])
def test_the_validation_household_is_calculated_where_modal_takes_the_snapshot(
    stand_in, monkeypatch, country
) -> None:
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")

    v2_household_snapshot.load_household_model_before_snapshot(
        country, application_name=APPLICATION_NAME
    )

    worker = HouseholdWorkerIdentity(
        application_name=APPLICATION_NAME,
        function_name=f"calculate_household_{country}",
    )
    assert stand_in.loaded == [country]
    # The release validation's one-adult household, under current law, for
    # the year requests most often name.
    assert stand_in.requests == [(country, datetime.now(UTC).year)]
    request = {"country": country, "year": datetime.now(UTC).year}
    (calculation,) = stand_in.calculations
    assert calculation["request"] == request
    assert calculation["worker"] == worker
    assert calculation["required_country"] == country
    # No telemetry runtime: no operation, span or call number before the
    # snapshot.
    dependencies = calculation.get("dependencies")
    assert dependencies is None or dependencies.runtime is None
    assert stand_in.checked == [
        {"outcome": {"status": "succeeded"}, "request": request, "worker": worker}
    ]


def test_a_failed_model_load_only_logs_a_warning_and_calculates_nothing(
    stand_in, monkeypatch, caplog
) -> None:
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")
    stand_in.load_error = ImportError("policyengine_us could not be imported")

    with caplog.at_level(logging.WARNING, logger=SNAPSHOT_LOGGER):
        v2_household_snapshot.load_household_model_before_snapshot(
            "us", application_name=APPLICATION_NAME
        )

    assert stand_in.calculations == []
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "US household model not loaded" in record.getMessage()


def test_a_failed_import_of_the_household_code_only_logs_a_warning(
    monkeypatch, caplog
) -> None:
    # An exception from the snapshot hook would fail the container's start,
    # and Modal would start the container again and again.
    import policyengine_simulation_executor

    monkeypatch.delattr(policyengine_simulation_executor, "household_calculation")
    monkeypatch.setitem(
        sys.modules, "policyengine_simulation_executor.household_calculation", None
    )

    with caplog.at_level(logging.WARNING, logger=SNAPSHOT_LOGGER):
        v2_household_snapshot.load_household_model_before_snapshot(
            "us", application_name=APPLICATION_NAME
        )

    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "US household model not loaded" in record.getMessage()


def test_a_successful_warm_up_writes_how_long_it_took_to_standard_error(
    stand_in, monkeypatch, capsys
) -> None:
    # The container's log then shows that Modal snapshotted it after the
    # calculation. Nothing has configured logging when the hook runs, so the
    # logging levels stay as they are: an INFO record would be dropped.
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")

    v2_household_snapshot.load_household_model_before_snapshot(
        "uk", application_name=APPLICATION_NAME
    )

    assert capsys.readouterr().err.startswith(
        "Warm-up household calculation before the UK snapshot took "
    )


@pytest.mark.parametrize(
    "failure",
    ["the calculation raises", "the outcome is not a validation result"],
)
def test_a_failed_warm_up_calculation_only_logs_a_warning(
    stand_in, monkeypatch, caplog, failure
) -> None:
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")
    if failure == "the calculation raises":
        stand_in.calculation_error = ValueError("the model could not be built")
    else:
        stand_in.check_error = RuntimeError(
            "calculate_household_uk did not calculate the validation household"
        )

    with caplog.at_level(logging.WARNING, logger=SNAPSHOT_LOGGER):
        v2_household_snapshot.load_household_model_before_snapshot(
            "uk", application_name=APPLICATION_NAME
        )

    assert stand_in.loaded == ["uk"]
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert "Warm-up household calculation failed" in record.getMessage()


@pytest.mark.parametrize("failing", [False, True])
def test_garbage_is_collected_after_the_warm_up_also_after_a_failure(
    stand_in, monkeypatch, failing
) -> None:
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")
    if failing:
        stand_in.calculation_error = ValueError("the model could not be built")
    collections: list[int] = []
    monkeypatch.setattr(
        gc, "collect", lambda *_: collections.append(len(stand_in.calculations)) or 0
    )

    v2_household_snapshot.load_household_model_before_snapshot(
        "us", application_name=APPLICATION_NAME
    )

    # A simulation's objects refer to each other, so only a collection frees
    # them before Modal takes the snapshot.
    assert collections == [1]


def _refuse_connections(monkeypatch) -> list[object]:
    """Make every socket connection fail; return the addresses tried."""
    attempted: list[object] = []

    def refuse_connection(_socket, address):
        attempted.append(address)
        msg = f"no connection before the snapshot: {address!r}"
        raise ConnectionRefusedError(msg)

    monkeypatch.setattr(socket.socket, "connect", refuse_connection)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse_connection)
    return attempted


@pytest.mark.parametrize("country", ["us", "uk"])
def test_the_installed_models_warm_up_with_no_connection_secret_or_warning(
    monkeypatch, caplog, country
) -> None:
    attempted = _refuse_connections(monkeypatch)
    environment = EnvironmentReadRecorder(os.environ)
    monkeypatch.setattr(os, "environ", environment)
    monkeypatch.setenv(SNAPSHOT_FLAG, "1")

    with caplog.at_level(logging.WARNING, logger=SNAPSHOT_LOGGER):
        v2_household_snapshot.load_household_model_before_snapshot(
            country, application_name=APPLICATION_NAME
        )

    # The household image holds only the database Secret, which no step
    # before the snapshot may read, and a connection made here would be dead
    # in every restored container.
    assert attempted == []
    assert environment.names_read & SECRET_ENVIRONMENT_NAMES == set()
    assert [
        record.getMessage()
        for record in caplog.records
        if record.name == SNAPSHOT_LOGGER
    ] == []
    # The hook kept the model, so a call after the restore loads nothing.
    misses_after_the_hook = (
        household_calculation.load_country_household_model.cache_info().misses
    )
    household_calculation.load_country_household_model(country)
    assert (
        household_calculation.load_country_household_model.cache_info().misses
        == misses_after_the_hook
    )
