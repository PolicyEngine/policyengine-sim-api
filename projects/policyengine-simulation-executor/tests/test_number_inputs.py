"""Number inputs in a household must be numbers."""

from __future__ import annotations

import copy
import math
from datetime import date
from types import SimpleNamespace

import pytest
from policyengine_core.enums import Enum
from policyengine_core.errors import SituationParsingError
from policyengine_simulation_executor.number_inputs import (
    parse_number_text,
    read_number_inputs,
)

VALUE_TYPES = {
    "age": int,
    "income": float,
    "is_student": bool,
    "state": Enum,
    "county": str,
    "born": date,
}
SYSTEM = SimpleNamespace(
    variables={
        name: SimpleNamespace(value_type=value_type)
        for name, value_type in VALUE_TYPES.items()
    },
    entities=[
        SimpleNamespace(key="person", plural="people"),
        SimpleNamespace(
            key="household",
            plural="households",
            roles=[SimpleNamespace(key="member", plural="members")],
        ),
    ],
)
HOUSEHOLD = {
    "people": {
        "abc": {
            "age": {"2026": 40, "2027": None},
            "income": {"2026": "1200"},
            "is_student": {"2026": True},
            "born": {"ETERNITY": "1986-01-01"},
        }
    },
    "households": {
        "home": {
            "members": ["abc"],
            "state": {"2026": "CA"},
            "county": {"2026": "Kings County"},
        }
    },
    "axes": [[{"name": "income", "min": 0, "max": 10, "count": 2}]],
}


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("1200", 1200),
        (" 12.5 ", 12.5),
        ("-3", -3),
        (".5", 0.5),
        ("5.", 5.0),
        ("1e3", 1000.0),
        ("Infinity", math.inf),
    ],
)
def test_text_that_writes_one_number_is_read(text: str, number: float) -> None:
    assert parse_number_text(text) == number


@pytest.mark.parametrize(
    "text",
    ["", " ", "abc", "12 apples", "1,200", "1_000", "nan", "1e999", "1\n", "1" * 101],
)
def test_other_text_is_no_number(text: str) -> None:
    assert parse_number_text(text) is None


def test_only_number_text_is_replaced() -> None:
    given = copy.deepcopy(HOUSEHOLD)

    result = read_number_inputs(given, SYSTEM)

    expected = copy.deepcopy(HOUSEHOLD)
    expected["people"]["abc"]["income"]["2026"] = 1200
    assert result == expected
    assert given == HOUSEHOLD


@pytest.mark.parametrize(
    "household",
    [
        {"people": {"you": {"income": {"2026": "abc"}}}},
        {"people": {"you": {"income": {"2025": 1, "2026": "abc"}}}},
        {"people": {"you": {"income": "abc"}}},
        {"people": {"you": {"income": {"2026": ["abc"]}}}},
        {"people": {"you": {"unknown": {"2026": "abc"}}}},
        {"people": {"state": {"income": {"2026": "abc"}}}},
        {"people": "abc"},
        {"person": {"income": {"2026": "abc"}}},
        {"income": {"2026": "abc"}},
        {"income": "abc"},
    ],
)
def test_other_text_is_refused_wherever_it_is(household: dict) -> None:
    with pytest.raises(SituationParsingError) as error:
        read_number_inputs(household, SYSTEM)
    assert "abc" not in str(error.value)


def test_the_error_names_a_period_as_it_was_given() -> None:
    household = {"people": {"you": {"income": {"2026": "abc"}}}}

    with pytest.raises(SituationParsingError) as error:
        read_number_inputs(household, SYSTEM)

    assert str(error.value) == str(
        {"people.you.income.2026": "Expected a number, not text."}
    )


@pytest.mark.parametrize("field", ["min", "max", "count", "index", "other"])
def test_axis_text_is_a_number_but_for_its_name_and_period(
    field: str,
) -> None:
    axis = {"name": "income", "period": "2026", "min": 0, "max": 9, "count": 2}

    result = read_number_inputs({"axes": [[axis | {field: "3"}]]}, SYSTEM)

    assert result == {"axes": [[axis | {field: 3}]]}
    for refused in ("abc", ["abc"], {"2026": "abc"}):
        with pytest.raises(SituationParsingError) as error:
            read_number_inputs({"axes": [[axis | {field: refused}]]}, SYSTEM)
        assert "abc" not in str(error.value)
