"""The parts a UK-wide API v2 run is calculated in, as task 4.3 · 1 chose them.

Only the UK-wide dataset is split: into 20 groups of constituencies, which
together hold each constituency the installed .py registers exactly once, so
every household is in one part. The local-area dataset's slowest part took
more than half its whole run, so it is never split.
"""

from __future__ import annotations

from importlib import import_module

import pytest
from policyengine.core.scoping_strategy import RegionGroupStrategy, RowFilterStrategy
from policyengine_simulation_executor import region_resolution
from policyengine_simulation_executor.prebuilt_cache.partition import (
    UK_REGION_GROUPS,
)

CONSTITUENCY_PREFIX = "constituency/"
UK_PART_COUNT = 20


@pytest.fixture(scope="module")
def uk_country_module():
    """Return the installed .py's UK module, as ``simulation_runtime`` loads it."""
    return import_module("policyengine.tax_benefit_models.uk")


def _uk_wide_parts() -> tuple[tuple[str, ...], ...]:
    return UK_REGION_GROUPS.get("default", ())


def test_only_the_uk_wide_dataset_is_split() -> None:
    # Task 4.3 · 1a measures the local-area dataset in 40 parts; until it
    # says to split it, it has none.
    assert set(UK_REGION_GROUPS) == {"default"}


def test_the_uk_wide_dataset_is_split_into_20_groups_of_constituencies() -> None:
    parts = _uk_wide_parts()

    assert len(parts) == UK_PART_COUNT
    for part in parts:
        assert part
        assert list(part) == sorted(part)
        assert all(code.startswith(CONSTITUENCY_PREFIX) for code in part)


@pytest.mark.parametrize("dataset_kind", sorted(UK_REGION_GROUPS))
def test_the_parts_hold_each_constituency_py_registers_once(
    uk_country_module, dataset_kind: str
) -> None:
    # No region type joins the last part, so a constituency a later .py
    # registers would be in no part; this fails first. It holds for each
    # dataset that is split, as each part's data check assumes.
    registered = [
        region.code
        for region in uk_country_module.model.region_registry.get_by_type(
            "constituency"
        )
    ]
    codes = [code for part in UK_REGION_GROUPS[dataset_kind] for code in part]

    assert len(codes) == len(set(codes))
    assert sorted(codes) == sorted(registered)


@pytest.mark.parametrize("dataset_kind", sorted(UK_REGION_GROUPS))
def test_each_part_keeps_the_households_of_its_constituencies(
    monkeypatch, uk_country_module, dataset_kind: str
) -> None:
    monkeypatch.setattr(
        region_resolution, "resolve_dataset_reference", lambda _country: "uk-data"
    )
    parts = UK_REGION_GROUPS[dataset_kind]
    assert parts

    for part in parts:
        resolution = region_resolution._resolve_region_group(
            country_module=uk_country_module,
            country="uk",
            params={"region_group": list(part)},
        )

        assert resolution.scoping_strategy == RegionGroupStrategy(
            members=[
                RowFilterStrategy(
                    variable_name="constituency_code_oa",
                    variable_value=code.removeprefix(CONSTITUENCY_PREFIX),
                )
                for code in part
            ]
        )
