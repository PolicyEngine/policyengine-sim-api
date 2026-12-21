"""The parts national calculations are split into, by country and dataset kind.

``US_REGION_GROUPS`` is the household-balanced 20-way US partition. One list
for both apps: API v2 splits national runs by it (``run_execution.partition``,
through ``SEGMENT_REGION_GROUPS``), the run_simulation app's segmented national
runs use it (``national_partition``), and the US level handlers precompute one
current-law baseline per group (``levels_us``). It lives here, rather than in
``run_execution``, because that package's ``__init__`` imports the v2
database code, which the run_simulation app's images don't install.

Provenance: computed from the dataset's household counts per state (LPT
greedy over per-state rows; no state needed splitting into districts).
Groups hold 2,440-3,042 of the 57,240 sample households each. Rebalance only
with a measured partition; group count and membership changes alter
per-child runtimes and every precomputed group baseline's key, not
correctness.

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
    ("state/hi", "state/ia", "state/wi"),
    ("state/ak", "state/ga", "state/la"),
    ("state/al", "state/co", "state/ri"),
    ("state/mn", "state/mo", "state/nh"),
    ("state/az", "state/de", "state/me"),
    ("state/ny", "state/wv"),
    ("state/in", "state/ky", "state/md"),
    ("state/mt", "state/sc", "state/wa"),
    ("state/id", "state/or", "state/tn"),
    ("state/ar", "state/nc", "state/nd"),
    ("state/dc", "state/ks", "state/mi"),
    ("state/ct", "state/oh", "state/vt"),
    ("state/nv", "state/va", "state/wy"),
    ("state/pa", "state/ut"),
    ("state/sd", "state/tx"),
    ("state/ca",),
    ("state/il", "state/ms"),
    ("state/fl", "state/nm"),
    ("state/ne", "state/nj"),
    ("state/ma", "state/ok"),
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
