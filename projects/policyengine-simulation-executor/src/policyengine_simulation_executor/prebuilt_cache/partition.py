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

# The parts of a UK-wide run, by the kind of dataset it is calculated on:
# ``default`` (the UK-wide dataset, whose parts name the UK's 12 regions as
# ``region/<NAME>`` codes) or ``local_area`` (the dataset the release routes
# UK area regions to, whose parts are groups of ``constituency/<code>``
# codes). Task 4.3 · 1 measures which datasets to split and into which parts;
# a dataset kind without an entry is never split, and no part result of it is
# precomputed (``levels_uk``).
UK_REGION_GROUPS: dict[str, tuple[tuple[str, ...], ...]] = {}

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
