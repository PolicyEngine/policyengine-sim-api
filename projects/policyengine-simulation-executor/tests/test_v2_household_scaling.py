"""Tests for the containers each v2 household function keeps running.

The deploy passes each environment's minimum container count and idle
window to ``modal deploy`` of ``src/modal/v2_app.py`` as environment
variables: production keeps one container per country running, with
extra containers stopped after ten idle minutes; staging keeps none, with
Modal's 60 seconds. Without them, as inside a Modal container, the
household functions keep none and use Modal's idle window.
"""

from __future__ import annotations

import importlib
import sys

import pytest
from fixtures.fake_modal import install_fake_modal
from src.modal import v2_household_scaling as scaling

MIN_CONTAINERS = "HOUSEHOLD_FUNCTION_MIN_CONTAINERS"
SCALEDOWN_WINDOW = "HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS"
HOUSEHOLD_FUNCTIONS = ("calculate_household_us", "calculate_household_uk")
# The classes the simulation service calls; the plain functions of the same
# method names stay for callers deployed before them.
HOUSEHOLD_CLASSES = ("HouseholdWorkerUS", "HouseholdWorkerUK")
OTHER_FUNCTIONS = ("validate_worker_us", "validate_worker_uk", "coordinate_report")


def _scaling(**environment: str) -> dict[str, int]:
    return scaling.household_function_scaling(environment, max_containers=20)


def test_the_variable_names_are_the_ones_the_deploy_sets():
    assert scaling.MIN_CONTAINERS_VARIABLE == MIN_CONTAINERS
    assert scaling.SCALEDOWN_WINDOW_VARIABLE == SCALEDOWN_WINDOW


@pytest.mark.parametrize(
    "environment",
    [{}, {MIN_CONTAINERS: "", SCALEDOWN_WINDOW: ""}],
    ids=["unset", "empty"],
)
def test_without_settings_no_container_is_kept(environment):
    assert scaling.household_function_scaling(environment, max_containers=20) == {
        "min_containers": 0
    }


def test_production_keeps_one_container_and_a_ten_minute_window():
    assert _scaling(**{MIN_CONTAINERS: "1", SCALEDOWN_WINDOW: "600"}) == {
        "min_containers": 1,
        "scaledown_window": 600,
    }


def test_staging_keeps_no_container_and_modals_sixty_seconds():
    assert _scaling(**{MIN_CONTAINERS: "0", SCALEDOWN_WINDOW: "60"}) == {
        "min_containers": 0,
        "scaledown_window": 60,
    }


@pytest.mark.parametrize(
    ("minimum", "window", "expected"),
    [
        ("20", "2", {"min_containers": 20, "scaledown_window": 2}),
        ("0", "3600", {"min_containers": 0, "scaledown_window": 3600}),
    ],
    ids=["most-containers-shortest-window", "longest-window"],
)
def test_the_limits_are_inclusive(minimum, window, expected):
    assert _scaling(**{MIN_CONTAINERS: minimum, SCALEDOWN_WINDOW: window}) == expected


@pytest.mark.parametrize(
    "minimum",
    ["-1", "1.5", "one", " 1", "1 ", "+1", "0x1", "٢", "21", "1000"],
)
def test_an_invalid_minimum_stops_the_deploy(minimum):
    with pytest.raises(ValueError, match=MIN_CONTAINERS):
        _scaling(**{MIN_CONTAINERS: minimum})


@pytest.mark.parametrize(
    "window", ["0", "1", "3601", "-60", "600s", "ten", "60.0", " 600", "٦٠٠"]
)
def test_an_invalid_idle_window_stops_the_deploy(window):
    with pytest.raises(ValueError, match=SCALEDOWN_WINDOW):
        _scaling(**{MIN_CONTAINERS: "1", SCALEDOWN_WINDOW: window})


def test_the_minimum_may_not_exceed_the_functions_container_limit():
    with pytest.raises(ValueError, match="at most 3"):
        scaling.household_function_scaling({MIN_CONTAINERS: "4"}, max_containers=3)

    assert scaling.household_function_scaling(
        {MIN_CONTAINERS: "3"}, max_containers=3
    ) == {"min_containers": 3}


def _load_v2_app(monkeypatch):
    install_fake_modal(monkeypatch)
    sys.modules.pop("src.modal.v2_images", None)
    sys.modules.pop("src.modal.v2_app", None)
    return importlib.import_module("src.modal.v2_app")


@pytest.fixture
def without_household_settings(monkeypatch):
    monkeypatch.delenv(MIN_CONTAINERS, raising=False)
    monkeypatch.delenv(SCALEDOWN_WINDOW, raising=False)
    yield
    # Later tests import the module without these settings.
    sys.modules.pop("src.modal.v2_app", None)


def test_a_production_deploy_keeps_a_household_container_for_each_country(
    monkeypatch, without_household_settings
):
    monkeypatch.setenv(MIN_CONTAINERS, "1")
    monkeypatch.setenv(SCALEDOWN_WINDOW, "600")

    module = _load_v2_app(monkeypatch)
    classes = dict(module.app.cls_calls)
    functions = dict(module.app.function_calls)

    for class_name in HOUSEHOLD_CLASSES:
        assert classes.get(class_name, {}).get("min_containers") == 1
        assert classes.get(class_name, {}).get("scaledown_window") == 600
        # Unchanged: extra containers still stop at 20.
        assert classes.get(class_name, {}).get("max_containers") == 20
    # The plain functions keep no container running, so production doesn't
    # run two for each country.
    for function_name in HOUSEHOLD_FUNCTIONS:
        assert functions[function_name].get("min_containers") == 0
        assert "scaledown_window" not in functions[function_name]
        assert functions[function_name]["max_containers"] == 20
    assert getattr(module, "HOUSEHOLD_FUNCTION_SCALING", None) == {
        "min_containers": 1,
        "scaledown_window": 600,
    }


def test_the_settings_apply_only_to_the_household_functions(
    monkeypatch, without_household_settings
):
    monkeypatch.setenv(MIN_CONTAINERS, "1")
    monkeypatch.setenv(SCALEDOWN_WINDOW, "600")

    module = _load_v2_app(monkeypatch)
    functions = dict(module.app.function_calls)

    for function_name in OTHER_FUNCTIONS:
        assert "min_containers" not in functions[function_name]
        assert "scaledown_window" not in functions[function_name]
    for class_name, options in module.app.cls_calls:
        if class_name in HOUSEHOLD_CLASSES:
            continue
        assert "min_containers" not in options
        assert "scaledown_window" not in options


def test_without_the_settings_the_household_functions_keep_no_container(
    monkeypatch, without_household_settings
):
    """As in a Modal container, or a deploy that sets neither."""
    module = _load_v2_app(monkeypatch)
    classes = dict(module.app.cls_calls)
    functions = dict(module.app.function_calls)

    for class_name in HOUSEHOLD_CLASSES:
        assert classes.get(class_name, {}).get("min_containers") == 0
        assert "scaledown_window" not in classes.get(class_name, {})
    for function_name in HOUSEHOLD_FUNCTIONS:
        assert functions[function_name].get("min_containers") == 0
        assert "scaledown_window" not in functions[function_name]


@pytest.mark.parametrize(
    ("variable", "value"),
    [(MIN_CONTAINERS, "one"), (MIN_CONTAINERS, "21"), (SCALEDOWN_WINDOW, "1")],
)
def test_an_invalid_setting_stops_the_v2_app_deploy(
    monkeypatch, without_household_settings, variable, value
):
    monkeypatch.setenv(MIN_CONTAINERS, "1")
    monkeypatch.setenv(variable, value)

    with pytest.raises(ValueError, match=variable):
        _load_v2_app(monkeypatch)
