"""Tests for the kind of run an annual job's request asks for."""

import pytest
from policyengine_simulation_contract.job_progress import JobExecution
from policyengine_simulation_contract.job_run_kind import (
    JobRunKind,
    is_plain_national_macro,
    job_run_kind,
    should_run_segmented_national,
)

NATIONAL = {"country": "us", "scope": "macro", "time_period": "2026"}
LABOR_SUPPLY_REFORM = {
    "gov.simulation.labor_supply_responses.elasticities.income.all": {
        "2026-01-01.2100-12-31": -0.05
    }
}


class TestIsPlainNationalMacro:
    def test__plain_national_shape(self):
        assert is_plain_national_macro(dict(NATIONAL)) is True

    @pytest.mark.parametrize(
        "overrides",
        [
            {"region": "state/ut"},
            {"region_group": ["state/hi"]},
            {"country": "uk"},
            {"scope": "household"},
            {"scope": None},
        ],
    )
    def test__non_national_shapes(self, overrides):
        assert is_plain_national_macro({**NATIONAL, **overrides}) is False

    def test__the_segmented_option_does_not_change_the_shape(self):
        assert is_plain_national_macro({**NATIONAL, "segmented": False}) is True

    @pytest.mark.parametrize("region", ["us", "US", " us "])
    def test__the_country_as_region_is_national(self, region):
        # API v1 sends region "us" on every national run.
        assert is_plain_national_macro({**NATIONAL, "region": region}) is True


class TestShouldRunSegmentedNational:
    def test__plain_us_national_macro_is_segmented(self):
        assert should_run_segmented_national(dict(NATIONAL)) is True

    @pytest.mark.parametrize(
        "overrides",
        [
            {"region": "state/ut"},
            {"region_group": ["state/hi", "state/ia"]},
            {"segmented": False},
            {"country": "uk"},
            {"scope": "household"},
            {"scope": None},
            {"include_cliffs": True},
        ],
    )
    def test__other_requests_run_in_one_piece(self, overrides):
        assert should_run_segmented_national({**NATIONAL, **overrides}) is False

    def test__explicit_segmented_true_is_segmented(self):
        assert should_run_segmented_national({**NATIONAL, "segmented": True}) is True

    @pytest.mark.parametrize("policy_key", ["reform", "baseline"])
    def test__labor_supply_reforms_run_in_one_piece(self, policy_key):
        params = {**NATIONAL, policy_key: LABOR_SUPPLY_REFORM}
        assert should_run_segmented_national(params) is False

    def test__other_reforms_stay_segmented(self):
        params = {
            **NATIONAL,
            "reform": {
                "gov.irs.credits.ctc.refundable.fully_refundable": {
                    "2023-01-01.2100-12-31": True
                }
            },
        }
        assert should_run_segmented_national(params) is True


class TestJobRunKind:
    @pytest.mark.parametrize(
        ("request_fields", "expected_kind"),
        [
            (
                {"country": "us", "region": "us"},
                JobRunKind(
                    country="us",
                    region_type="national",
                    execution=JobExecution.SEGMENTED,
                ),
            ),
            (
                {"country": "us", "segmented": False},
                JobRunKind(
                    country="us",
                    region_type="national",
                    execution=JobExecution.MONOLITHIC,
                ),
            ),
            (
                {"country": "us", "region": "state/ut"},
                JobRunKind(
                    country="us",
                    region_type="state",
                    execution=JobExecution.MONOLITHIC,
                ),
            ),
            (
                {"country": "us", "region": "congressional_district/UT-01"},
                JobRunKind(
                    country="us",
                    region_type="congressional_district",
                    execution=JobExecution.MONOLITHIC,
                ),
            ),
            (
                {"country": "uk"},
                JobRunKind(
                    country="uk",
                    region_type="national",
                    execution=JobExecution.MONOLITHIC,
                ),
            ),
            (
                {"country": "UK", "region": "constituency/Aldershot"},
                JobRunKind(
                    country="uk",
                    region_type="constituency",
                    execution=JobExecution.MONOLITHIC,
                ),
            ),
        ],
    )
    def test__a_macro_request_names_its_country_region_type_and_run_type(
        self, request_fields, expected_kind
    ):
        assert job_run_kind({"scope": "macro", **request_fields}) == expected_kind

    def test__a_region_code_of_no_known_type_keeps_the_run_type(self):
        kind = job_run_kind({"country": "us", "scope": "macro", "region": "Utah"})

        assert kind == JobRunKind(
            country="us", region_type=None, execution=JobExecution.MONOLITHIC
        )

    @pytest.mark.parametrize(
        "request_fields",
        [
            {"country": "us", "scope": "household"},
            {"country": "us"},
            {"country": "uk", "scope": "macro", "breakdown": "local_areas"},
            {"country": "ca", "scope": "macro"},
            {"country": "us", "scope": "macro", "region_group": ["state/hi"]},
        ],
    )
    def test__runs_the_estimates_do_not_describe_have_no_kind(self, request_fields):
        assert job_run_kind(request_fields) is None

    def test__the_kind_round_trips_through_json(self):
        kind = JobRunKind(
            country="us", region_type="national", execution=JobExecution.SEGMENTED
        )

        assert JobRunKind.model_validate(kind.model_dump(mode="json")) == kind
