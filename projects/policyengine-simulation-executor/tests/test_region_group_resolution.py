"""Unit tests for region-group resolution (B2) and the district-impact regions (B3)."""

from unittest.mock import MagicMock

import pytest
from policyengine.core.scoping_strategy import (
    RegionGroupStrategy,
    RowFilterStrategy,
    WeightReplacementStrategy,
)
from policyengine_simulation_executor import region_resolution
from policyengine_simulation_executor import simulation_runtime as sr
from policyengine_simulation_executor.simulation_output_geographic import (
    _should_build_us_congressional_district_impact as should_build_districts,
)


def _region_with(strategy):
    region = MagicMock()
    region.scoping_strategy = strategy
    return region


def _country_module(regions: dict):
    module = MagicMock()
    module.model.get_region.side_effect = regions.get
    return module


def _state(fips):
    return RowFilterStrategy(variable_name="state_fips", variable_value=fips)


class TestResolveRegionGroup:
    def test__builds_region_group_strategy_from_members(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution,
            "resolve_dataset_reference",
            lambda _country: "us-national",
        )
        cm = _country_module(
            {"state/hi": _region_with(_state(15)), "state/ia": _region_with(_state(19))}
        )
        res = region_resolution._resolve_region_group(
            country_module=cm,
            country="us",
            params={"region_group": ["state/hi", "state/ia"]},
        )
        assert isinstance(res.scoping_strategy, RegionGroupStrategy)
        assert len(res.scoping_strategy.members) == 2
        assert res.code.startswith("region_group/")
        assert res.dataset_reference == "us-national"

    def test__code_is_member_order_independent(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )
        cm = _country_module(
            {"state/hi": _region_with(_state(15)), "state/ia": _region_with(_state(19))}
        )
        a = region_resolution._resolve_region_group(
            country_module=cm,
            country="us",
            params={"region_group": ["state/hi", "state/ia"]},
        )
        b = region_resolution._resolve_region_group(
            country_module=cm,
            country="us",
            params={"region_group": ["state/ia", "state/hi"]},
        )
        assert a.code == b.code

    def test__rejects_unknown_member(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )
        cm = _country_module({})  # get_region returns None
        with pytest.raises(ValueError, match="Unsupported"):
            region_resolution._resolve_region_group(
                country_module=cm, country="us", params={"region_group": ["state/zz"]}
            )

    def test__rejects_weight_replacement_member(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )
        weight_replacement = WeightReplacementStrategy(
            weight_matrix_bucket="b",
            weight_matrix_key="k",
            lookup_csv_bucket="b",
            lookup_csv_key="l",
            region_code="E14001234",
        )
        cm = MagicMock()
        cm.model.get_region.return_value = _region_with(weight_replacement)
        with pytest.raises(ValueError, match="not a row-filter"):
            region_resolution._resolve_region_group(
                country_module=cm, country="us", params={"region_group": ["state/hi"]}
            )

    def test__requires_nonempty_group(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )
        cm = _country_module({})
        with pytest.raises(ValueError, match="at least one"):
            region_resolution._resolve_region_group(
                country_module=cm, country="us", params={"region_group": []}
            )

    def test__resolve_region_dispatches_to_group(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )
        cm = _country_module({"state/hi": _region_with(_state(15))})
        res = sr.resolve_region(
            country_module=cm, country="us", params={"region_group": ["state/hi"]}
        )
        assert isinstance(res.scoping_strategy, RegionGroupStrategy)


class TestUkPartRegions:
    """The UK's parts on its default dataset name its regions as ``region/<NAME>``.

    The UK model lists no such region, so the simulation service resolves each
    to the row filter on the model's ``region`` variable that the model's own
    nations use.
    """

    def test__resolves_the_regions_the_uk_model_does_not_list(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "uk-x"
        )
        uk_module = _country_module({})

        resolution = region_resolution._resolve_region_group(
            country_module=uk_module,
            country="uk",
            params={"region_group": ["region/LONDON", "region/NORTHERN_IRELAND"]},
        )

        assert resolution.scoping_strategy == RegionGroupStrategy(
            members=[
                RowFilterStrategy(variable_name="region", variable_value="LONDON"),
                RowFilterStrategy(
                    variable_name="region", variable_value="NORTHERN_IRELAND"
                ),
            ]
        )
        assert resolution.code == "region_group/region/LONDON+region/NORTHERN_IRELAND"
        assert resolution.dataset_reference == "uk-x"

    def test__a_region_the_uk_model_lists_keeps_the_models_filter(self, monkeypatch):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "uk-x"
        )
        listed = RowFilterStrategy(variable_name="region", variable_value="WALES")
        uk_module = _country_module({"country/wales": _region_with(listed)})

        resolution = region_resolution._resolve_region_group(
            country_module=uk_module,
            country="uk",
            params={"region_group": ["country/wales", "region/SCOTLAND"]},
        )

        assert resolution.scoping_strategy.members == [
            listed,
            RowFilterStrategy(variable_name="region", variable_value="SCOTLAND"),
        ]

    @pytest.mark.parametrize(
        ("country", "code"),
        [("uk", "region/ATLANTIS"), ("us", "region/LONDON")],
    )
    def test__refuses_another_region(self, monkeypatch, country, code):
        monkeypatch.setattr(
            region_resolution, "resolve_dataset_reference", lambda _country: "x"
        )

        with pytest.raises(ValueError, match="Unsupported"):
            region_resolution._resolve_region_group(
                country_module=_country_module({}),
                country=country,
                params={"region_group": [code]},
            )


class TestCongressionalDistrictRegions:
    def test__allows_states(self):
        assert should_build_districts("state/ca") is True
        assert should_build_districts("STATE/CA") is True

    def test__rejects_national_and_group(self):
        assert should_build_districts(None) is False
        assert should_build_districts("us") is False
        assert should_build_districts("region_group/state/hi+state/ia") is False

    def test__rejects_district_and_place(self):
        assert should_build_districts("congressional_district/CA-01") is False
        assert should_build_districts("place/CA-12345") is False

    def test__rejects_a_bare_state_code_as_v2_aggregation_passes_it(self):
        # The main runtime spells a state region state/xx before it gets here;
        # API v2 aggregation passes the region as the request sent it.
        assert should_build_districts("ut") is False
        assert should_build_districts("UT") is False
