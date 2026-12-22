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

# The most parts one run may be split into, so every part's index is below it:
# the length of the longest list in ``SEGMENT_REGION_GROUPS``.
MAX_SEGMENT_COUNT = 20

# The parts of a national run, by country and dataset kind.
SEGMENT_REGION_GROUPS: Mapping[tuple[str, DatasetKind], tuple[tuple[str, ...], ...]] = (
    MappingProxyType({("us", "default"): US_REGION_GROUPS})
)

# By country and dataset kind: the region types a part's codes may have (the
# text before a code's first ``/``), and the one type whose registered regions
# that no part names join the last part, or None when none join it.
SEGMENT_REGION_TYPE: Mapping[
    tuple[str, DatasetKind], tuple[tuple[str, ...], str | None]
] = MappingProxyType({("us", "default"): (("state",), "state")})

# Parameter prefixes whose reforms are never split, by country: a simulation
# whose policy sets a parameter that starts with one is calculated whole.
UNSPLIT_POLICY_PREFIXES: Mapping[str, tuple[str, ...]] = MappingProxyType({"us": ()})
