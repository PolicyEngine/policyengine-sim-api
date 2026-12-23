"""The parts national calculations are split into, by country and dataset kind.

``US_REGION_GROUPS`` is the household-balanced 20-way US partition. One list
for both apps: API v2 splits national runs by it (``run_execution.partition``,
through ``SEGMENT_REGION_GROUPS``), the run_simulation app's segmented national
runs use it (``national_partition``), and the US level handlers precompute one
current-law baseline per group (``levels_us``). It lives here, rather than in
``run_execution``, because that package's ``__init__`` imports the v2
database code, which the run_simulation app's images don't install.

Provenance: computed from the US national build
``populace-us-2024-3b3de63-5f8ee819d241-20261216T170247Z``, which holds
103,899 sample households. Their counts per state were divided by LPT greedy:
the states, largest first, each went to the group with the fewest households
so far, and among equal groups to the one started first. No state was split
into districts. Groups hold 4,586-6,289 households each; the largest,
California alone, is 1.21 times the total divided by 20.

Order: the groups are listed in ascending household count, ties broken by the
first state's code, and the states of a group alphabetically. A group's
position is its ``segment_index``, and the first group is the one the worker
check and the snapshot warm-up calculate. A state that the country model
registers but this list lacks is added to the last group
(``run_execution.partition.segment_region_groups_for_model``).

Divide the states again only from a build's measured counts; group count and
membership changes alter per-child runtimes and every precomputed group
baseline's key, not correctness.

API v2's split code names no country itself: it reads every country's parts
and rules from the read-only tables below. A dataset kind is ``default``, or
``local_area`` for a UK or nation run on the local-area dataset
(``run_execution.local_area_datasets.calculates_on_local_area_dataset``). A
country and dataset kind with no entry in ``SEGMENT_REGION_GROUPS`` is never
split.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from .uk_local_area_parts import UK_LOCAL_AREA_PARTS
from .uk_national_parts import UK_NATIONAL_PARTS

if TYPE_CHECKING:
    from collections.abc import Mapping

# The kind of dataset a run is calculated on, as the tables below key it.
type DatasetKind = Literal["default", "local_area"]

US_REGION_GROUPS: tuple[tuple[str, ...], ...] = (
    ("state/il", "state/ms"),
    ("state/oh", "state/wv"),
    ("state/ks", "state/pa"),
    ("state/tx",),
    ("state/ut", "state/wa", "state/wy"),
    ("state/ia", "state/ny"),
    ("state/me", "state/nm", "state/tn"),
    ("state/ga", "state/id", "state/vt"),
    ("state/md", "state/ri", "state/va"),
    ("state/de", "state/in", "state/sc"),
    ("state/mo", "state/mt", "state/wi"),
    ("state/al", "state/hi", "state/mn"),
    ("state/fl", "state/nd"),
    ("state/ky", "state/nc", "state/sd"),
    ("state/ar", "state/dc", "state/ma"),
    ("state/ak", "state/mi", "state/nv"),
    ("state/la", "state/nh", "state/or"),
    ("state/az", "state/co", "state/ct"),
    ("state/ne", "state/nj", "state/ok"),
    ("state/ca",),
)

# The parts of a UK-wide run, by the kind of dataset it is calculated on
# (``default``, the UK-wide dataset, or ``local_area``, the dataset the
# release routes UK area regions to). A dataset kind without an entry is never
# split, and no part result of it is precomputed (``levels_uk``).
#
# Provenance: tasks 4.3 · 1 and 4.3 · 1a measured each dataset of .py 6.25.2
# in parts on the staging deployment; each list's module gives its figures.
# Every household of both datasets has a ``constituency_code_oa`` .py
# registers, so each dataset's parts are groups of constituencies: the 650
# constituencies, the one with most households first, each to the group with
# fewest households so far (the first such group on a tie), as
# ``US_REGION_GROUPS`` was made, with codes sorted in each group. Each
# dataset's parts hold each constituency .py registers exactly once, so none
# joins the last part (``SEGMENT_REGION_TYPE``), and a part's dataset is
# refused if any of its households is in a constituency no part names
# (``run_execution.uk_part_data``). Rebalance only with a measured partition;
# changing the groups changes every precomputed part result's key, not
# results.
UK_REGION_GROUPS: dict[DatasetKind, tuple[tuple[str, ...], ...]] = {
    "default": UK_NATIONAL_PARTS,
    "local_area": UK_LOCAL_AREA_PARTS,
}

# Parameter prefixes whose reforms keep a UK-wide run whole: policyengine-uk
# 3.0.1 totals these over every household simulated (the employer National
# Insurance incidence and the budget contributions under
# ``gov.contrib.policyengine``, and the spending scaled by
# ``policyengine_uk/reforms/policyengine/adjust_budgets.py``), so a part
# would get another total than the whole run. Searched for sums, medians,
# quantiles, ranks and cumulative sums over every household in the whole
# package; the only other such columns are the income and wealth tenths and
# relative poverty, which a report calculates again after the merge. The
# changes in 3.12.3, which .py 6.28.10 pins, add none.
UK_UNSPLIT_POLICY_PREFIXES: tuple[str, ...] = (
    "gov.contrib.policyengine.budget",
    "gov.contrib.policyengine.employer_ni",
    "gov.dfe.education_spending",
    "gov.dft.spending",
    "gov.dhsc.spending",
)

# The parts of a national run, by country and dataset kind.
SEGMENT_REGION_GROUPS: Mapping[tuple[str, DatasetKind], tuple[tuple[str, ...], ...]] = (
    MappingProxyType(
        {
            ("us", "default"): US_REGION_GROUPS,
            **{("uk", kind): parts for kind, parts in UK_REGION_GROUPS.items()},
        }
    )
)

# The most parts one run may be split into, so every part's index is below it:
# the length of the longest list in ``SEGMENT_REGION_GROUPS``.
MAX_SEGMENT_COUNT = max(len(parts) for parts in SEGMENT_REGION_GROUPS.values())

# By country and dataset kind: the region types a part's codes may have (the
# text before a code's first ``/``), and the one type whose registered regions
# that no part names join the last part, or None when none join it.
SEGMENT_REGION_TYPE: Mapping[
    tuple[str, DatasetKind], tuple[tuple[str, ...], str | None]
] = MappingProxyType(
    {
        ("us", "default"): (("state",), "state"),
        # Each UK part names constituencies, and its dataset's parts hold
        # each one .py registers, so none joins the last part.
        **{("uk", kind): (("constituency",), None) for kind in UK_REGION_GROUPS},
    }
)

# Parameter prefixes whose reforms are never split, by country: a simulation
# whose policy sets a parameter that starts with one is calculated whole.
UNSPLIT_POLICY_PREFIXES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {"us": (), "uk": UK_UNSPLIT_POLICY_PREFIXES}
)
