"""The report type an annual simulation request names for its run record.

The ``run_simulation`` worker records a request's fields as its operation
attributes, so a request's ``report_type`` reaches its run record, and a
segmented run's children copy it into theirs. The budget-window batch names
each year it starts ``budget_window_year``; the worker names every other
request ``single_year``. Callers can't send the field: the gateway's request
models refuse fields they don't declare.
"""

from __future__ import annotations

REPORT_TYPE_PARAM = "report_type"

# One year inside a multi-year (budget-window) report.
BUDGET_WINDOW_YEAR_REPORT_TYPE = "budget_window_year"
# Any other annual simulation: a single-year report.
SINGLE_YEAR_REPORT_TYPE = "single_year"
