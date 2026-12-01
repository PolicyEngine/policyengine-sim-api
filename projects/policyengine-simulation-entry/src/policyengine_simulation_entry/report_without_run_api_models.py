"""The answer of ``POST /reports/without-run``: a report and its simulations.

API v1's one-time migration (D4 · 0) creates each saved report's report
this way, with no run; app v3 starts a report's first run when someone
opens it (``POST /reports/{report_id}/runs``). The request is
``POST /reports``' own body (``report_api_models.ReportRequest``).
"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

# The kinds of report ``POST /reports`` takes, as its bodies name them.
ReportType = Literal["economy", "budget_window", "household"]


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ReportWithoutRunYear(_Answer):
    """A budget window's year and its sides' simulations."""

    year: int
    baseline_simulation_id: UUID
    reform_simulation_id: UUID


class ReportWithoutRunCreated(_Answer):
    """The report a create without a run ended on, and its simulations.

    The report and its simulations are found by the key ``POST /reports``
    uses, or created; a report found keeps whatever runs it has, and nothing
    is started either way. ``reform_simulation_id`` is null only for a
    household report of the baseline alone. A budget window's sides are its
    first year's, and ``years`` names every year's, earliest first; other
    reports leave ``years`` out.
    """

    report_id: UUID
    report_type: ReportType
    baseline_simulation_id: UUID
    reform_simulation_id: UUID | None
    # Left out of the answer for a report that isn't a budget window.
    years: list[ReportWithoutRunYear] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
