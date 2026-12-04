"""How a re-run reads a stored report's kind from its ``reports.type``.

A report of a type the service doesn't write, or whose type disagrees with its
window size or household, is ``unsupported``, so it is not re-run. API v1's
``ck_reports_type`` refuses such a row once its revision ``24b571d7d079`` has
run, so these tests call the function that reads the kind directly, with no
database. Until that revision runs, a budget window the service stored before
it wrote ``budget_window`` still names ``economy``, and a report may have no
type or another one.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from policyengine_simulation_persistence.rerun_definitions import _report_kind

HOUSEHOLD_ID = UUID("33333333-4444-5555-6666-777777777777")


@pytest.mark.parametrize(
    ("report_type", "budget_window_size", "household_id"),
    [
        # A budget window stored before the service wrote ``budget_window``,
        # until API v1's revision rewrites it.
        pytest.param("economy", 3, None, id="economy-with-a-window"),
        pytest.param("budget_window", None, None, id="window-without-a-window"),
        pytest.param("household", None, None, id="household-without-a-household"),
        pytest.param("economy", None, HOUSEHOLD_ID, id="economy-with-a-household"),
        pytest.param(None, None, HOUSEHOLD_ID, id="no-type-with-a-household"),
    ],
)
def test_a_report_whose_type_disagrees_with_its_columns_is_unsupported(
    report_type: str | None,
    budget_window_size: int | None,
    household_id: UUID | None,
) -> None:
    assert _report_kind(report_type, household_id, budget_window_size) == (
        "unsupported"
    )


def test_a_report_of_another_type_is_read_as_unsupported() -> None:
    assert _report_kind("custom_total", None, None) == "unsupported"


def test_a_report_with_no_type_is_read_as_unsupported() -> None:
    assert _report_kind(None, None, None) == "unsupported"
