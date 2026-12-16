"""The v2 functions run at least as many reports at once as API v1.

API v1's simulation worker runs 100 reports at once, each in one container;
the v2 coordinator runs 118. A v2 report takes one coordinator call, which
waits for up to two simulation calls, and a US national simulation call
waits for one segment call per region group. A US nationwide report's
congressional district map runs one report per state, the 50 states and DC,
and a budget window runs at most ``BUDGET_WINDOW_MAX_RUNNING_YEARS`` years at
once, each year one coordinator call.

Until the comparison path is removed, the comparison reports the simulation
service starts for API v1 requests take some of the coordinator's containers.

A call queued behind a function's container limit counts against its
caller's wait. The simulation workers therefore have room for both
simulation calls of every coordinator call; the simulation runs and cliff
calculations the simulation service starts directly share these containers.
The segment function has room for 50 split US simulation calls at once,
whoever started them: the segments of 25 US national reports, more than API
v1's 15 (300 segment containers over 20 region groups). Beyond that, a
segment waits for a free container, and the wait comes out of its simulation
worker's timeout.
"""

from __future__ import annotations

from policyengine_simulation_executor.run_execution.partition import (
    US_REGION_GROUPS,
)
from policyengine_simulation_persistence.worker_stores import (
    BUDGET_WINDOW_MAX_RUNNING_YEARS,
)
from test_v2_app import _load, declared_modal_options

# The reports the coordinator has room for at once: one district map's state
# reports, budget windows at their cap, and other reports.
STATE_REPORTS_PER_DISTRICT_MAP = 51
WINDOWS_AT_ONCE = 3
OTHER_REPORTS = 37
SIMULATIONS_PER_REPORT = 2
US_NATIONAL_REPORTS_SEGMENTED_AT_ONCE = 25


def test_the_coordinator_holds_a_district_map_three_windows_and_other_reports(
    monkeypatch,
) -> None:
    functions = declared_modal_options(_load(monkeypatch))

    assert (
        functions["coordinate_report"]["max_containers"]
        == STATE_REPORTS_PER_DISTRICT_MAP
        + WINDOWS_AT_ONCE * BUDGET_WINDOW_MAX_RUNNING_YEARS
        + OTHER_REPORTS
        == 118
    )


def test_each_simulation_worker_holds_both_simulations_of_every_coordinator(
    monkeypatch,
) -> None:
    functions = declared_modal_options(_load(monkeypatch))
    coordinators = functions["coordinate_report"]["max_containers"]

    for worker in ("run_single_simulation_us", "run_single_simulation_uk"):
        assert (
            functions[worker]["max_containers"]
            == SIMULATIONS_PER_REPORT * coordinators
            == 236
        )


def test_the_segments_of_25_us_national_reports_run_at_once(monkeypatch) -> None:
    functions = declared_modal_options(_load(monkeypatch))

    assert (
        functions["run_single_simulation_segment_us"]["max_containers"]
        == US_NATIONAL_REPORTS_SEGMENTED_AT_ONCE
        * SIMULATIONS_PER_REPORT
        * len(US_REGION_GROUPS)
        == 1000
    )
