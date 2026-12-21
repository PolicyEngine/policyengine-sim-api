"""The household-balanced 20-way US partition for segmented national calculations.

One list for both apps: API v2 segments national runs by it
(``run_execution.partition``), the run_simulation app's segmented national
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
"""

from __future__ import annotations

from .uk_local_area_parts import UK_LOCAL_AREA_PARTS
from .uk_national_parts import UK_NATIONAL_PARTS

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
UK_REGION_GROUPS: dict[str, tuple[tuple[str, ...], ...]] = {
    "default": UK_NATIONAL_PARTS,
    "local_area": UK_LOCAL_AREA_PARTS,
}

# The most parts one run may be split into, so every part's index is below it:
# the length of the longest list of parts, the local-area dataset's 40. A
# whole-US run keeps its 20.
MAX_SEGMENT_COUNT = max(
    len(parts) for parts in (US_REGION_GROUPS, *UK_REGION_GROUPS.values())
)

# Parameter prefixes whose reforms keep a UK-wide run whole: policyengine-uk
# 3.0.1 totals these over every household simulated (the employer National
# Insurance incidence and the budget contributions under
# ``gov.contrib.policyengine``, and the spending scaled by
# ``policyengine_uk/reforms/policyengine/adjust_budgets.py``), so a part
# would get another total than the whole run. Searched for sums, medians,
# quantiles, ranks and cumulative sums over every household in the whole
# package; the only other such columns are the income and wealth tenths and
# relative poverty, which a report calculates again after the merge.
UK_UNSPLIT_POLICY_PREFIXES: tuple[str, ...] = (
    "gov.contrib.policyengine.budget",
    "gov.contrib.policyengine.employer_ni",
    "gov.dfe.education_spending",
    "gov.dft.spending",
    "gov.dhsc.spending",
)
