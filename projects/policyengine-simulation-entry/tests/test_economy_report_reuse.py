"""Report submission reuse with real persistence lookups and an in-memory session."""

from __future__ import annotations

import asyncio

import pytest
from economy_reuse_fakes import ReusingEconomyStore
from economy_service_fakes import REPORT_BODY, FakeCaller, service
from policyengine_simulation_entry.economy_api_models import EconomyReportRequest

_NULL_SELECTIONS = [
    pytest.param({}, "scenario", id="scenario"),
    pytest.param({}, "forecast_content_sha256", id="forecast-hash"),
    pytest.param({"geography_kind": "national"}, "geography_id", id="national-id"),
]


def _submit_twice(first_selection, second_selection):
    caller = FakeCaller()
    submissions = service(ReusingEconomyStore(), caller=caller)
    body = {name: value for name, value in REPORT_BODY.items() if name != "spm"}
    body["include_cliffs"] = False

    async def submit(selection):
        fields = {} if selection is None else {"spm": selection}
        return await submissions.submit_report(
            EconomyReportRequest.model_validate(body | fields),
            request_id="test-reuse",
            observability_context=None,
        )

    async def both():
        return await submit(first_selection), await submit(second_selection)

    first, second = asyncio.run(both())
    return first, second, caller


def _simulation_runs(report):
    return report.baseline_simulation_run_id, report.reform_simulation_run_id


def test_identical_report_requests_reuse_their_runs():
    first, second, caller = _submit_twice({}, {})
    assert _simulation_runs(first) == _simulation_runs(second)
    assert first.report_run_id == second.report_run_id
    assert len(caller.report_runs) == 1


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and an empty SPM selection can split simulation-run reuse",
)
def test_omitted_and_empty_spm_reuse_the_same_simulation_runs():
    first, second, _ = _submit_twice(None, {})
    assert _simulation_runs(first) == _simulation_runs(second)


@pytest.mark.parametrize(("selection", "null_field"), _NULL_SELECTIONS)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and a null default selector can split simulation-run reuse",
)
def test_null_spm_default_selectors_reuse_the_same_simulation_runs(
    selection, null_field
):
    first, second, _ = _submit_twice(selection, {**selection, null_field: None})
    assert _simulation_runs(first) == _simulation_runs(second)


@pytest.mark.parametrize(("selection", "null_field"), _NULL_SELECTIONS)
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Omission and a null default selector can split report-run reuse",
)
def test_null_spm_default_selectors_reuse_the_same_report_run(selection, null_field):
    first, second, _ = _submit_twice(selection, {**selection, null_field: None})
    assert first.report_run_id == second.report_run_id
