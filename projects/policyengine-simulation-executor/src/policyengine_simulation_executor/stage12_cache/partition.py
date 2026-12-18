"""The household-balanced 20-way US partition for segmented national calculations.

One list for both apps: Stage 12 segments national runs by it
(``stage12_runtime.partition``), the run_simulation app's segmented national
runs use it (``national_partition``), and the US level handlers precompute one
current-law baseline per group (``levels_us``). It lives here, rather than in
``stage12_runtime``, because that package's ``__init__`` imports the v2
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
(``stage12_runtime.partition.stage12_region_groups_for_model``).

Divide the states again only from a build's measured counts; group count and
membership changes alter per-child runtimes and every precomputed group
baseline's key, not correctness.
"""

from __future__ import annotations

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
