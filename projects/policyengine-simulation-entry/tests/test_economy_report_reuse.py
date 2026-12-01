"""Report submission reuse with real persistence lookups and an in-memory session."""

from __future__ import annotations

import asyncio

import pytest
from economy_reuse_fakes import ReusingEconomyStore
from economy_service_fakes import REPORT_BODY, FakeCaller, service
from policyengine_simulation_entry.economy_api_models import EconomyReportRequest

_SIDES = ("baseline", "reform")
_OTHER_POLICY_ID = "a0000000-0000-4000-8000-000000000001"
_NULL_SELECTIONS = [
    pytest.param({}, "scenario", id="scenario"),
    pytest.param({}, "forecast_content_sha256", id="forecast-hash"),
    pytest.param({"geography_kind": "national"}, "geography_id", id="national-id"),
]


def _submit_twice(first_selection, second_selection, **second_choices):
    caller = FakeCaller()
    submissions = service(ReusingEconomyStore(), caller=caller)
    body = {name: value for name, value in REPORT_BODY.items() if name != "spm"}
    body["include_cliffs"] = False

    async def submit(selection, **choices):
        fields = {} if selection is None else {"spm": selection}
        return await submissions.submit_report(
            EconomyReportRequest.model_validate(body | fields | choices),
            request_id="test-reuse",
            observability_context=None,
        )

    async def both():
        return await submit(first_selection), await submit(
            second_selection, **second_choices
        )

    first, second = asyncio.run(both())
    return first, second, caller


def _simulation_runs(report):
    return report.baseline_simulation_run_id, report.reform_simulation_run_id


def test_identical_report_requests_reuse_their_runs():
    first, second, caller = _submit_twice({}, {})
    assert _simulation_runs(first) == _simulation_runs(second)
    assert first.report_run_id == second.report_run_id
    assert len(caller.report_runs) == 1


def _unchanged_side_runs(first_selection, second_selection, side):
    # An existing report run returns its saved side IDs. Give the other
    # side a new policy to exercise simulation-run lookup independently.
    other = "reform" if side == "baseline" else "baseline"
    first, second, _ = _submit_twice(
        first_selection, second_selection, **{other: {"policy_id": _OTHER_POLICY_ID}}
    )
    if first.report_run_id == second.report_run_id:
        pytest.fail("Changing the other policy must produce a different report run")
    field = f"{side}_simulation_run_id"
    return getattr(first, field), getattr(second, field)


@pytest.mark.parametrize("side", _SIDES)
def test_distinct_reports_reuse_the_simulation_run_of_an_unchanged_side(side):
    first, second = _unchanged_side_runs({}, {}, side)
    assert first == second


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and an empty SPM selection can split simulation-run reuse",
)
def test_omitted_and_empty_spm_reuse_the_same_simulation_runs(side):
    first, second = _unchanged_side_runs(None, {}, side)
    assert first == second


@pytest.mark.parametrize("side", _SIDES)
@pytest.mark.parametrize(("selection", "null_field"), _NULL_SELECTIONS)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and a null default selector can split simulation-run reuse",
)
def test_null_spm_default_selectors_reuse_the_same_simulation_runs(
    selection, null_field, side
):
    first, second = _unchanged_side_runs(
        selection, {**selection, null_field: None}, side
    )
    assert first == second


@pytest.mark.parametrize(("selection", "null_field"), _NULL_SELECTIONS)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and a null default selector can split report-run reuse",
)
def test_null_spm_default_selectors_reuse_the_same_report_run(selection, null_field):
    first, second, _ = _submit_twice(selection, {**selection, null_field: None})
    assert first.report_run_id == second.report_run_id
