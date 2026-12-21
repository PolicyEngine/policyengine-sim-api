"""Names of the Modal classes that hold the v2 runtime's simulation workers.

The v2 application (``src/modal/v2_app.py`` in the executor) defines each
simulation worker as a method of a Modal class, so its containers restore from
a memory snapshot with the country's models already loaded:

- ``SimulationWorkerUS.run_single_simulation_us`` and
  ``SimulationWorkerUK.run_single_simulation_uk`` calculate one simulation.
  The report coordinator spawns them for a report's simulations, and the entry
  service for standalone simulation runs and cliff calculations.
- ``SimulationSegmentWorkerUS.run_single_simulation_segment_us`` calculates
  one region group of a segmented US simulation, in its own container pool.
- ``SimulationSegmentWorkerUK.run_single_simulation_segment_uk`` calculates
  one part of a UK-wide simulation calculated in parts, in its own pool.

Each method has the name the worker had as a plain Modal function. That name
is stored data: the v2 version manifest's ``single_simulation_callable`` and
the coordinator's context hold it. So callers keep the stored name and look
its class up here.

Callers start the workers only through these classes. Apps deployed before the
classes, such as older .py versions' apps, define the workers only as plain
functions with these names, so those calls fail there.
"""

from __future__ import annotations

from types import MappingProxyType

SEGMENT_WORKER_CLASS = "SimulationSegmentWorkerUS"
SEGMENT_WORKER_METHOD = "run_single_simulation_segment_us"
UK_SEGMENT_WORKER_CLASS = "SimulationSegmentWorkerUK"
UK_SEGMENT_WORKER_METHOD = "run_single_simulation_segment_uk"

# The method that calculates one part of a split simulation, by the
# simulation's country.
SEGMENT_WORKER_METHOD_BY_COUNTRY = MappingProxyType(
    {"us": SEGMENT_WORKER_METHOD, "uk": UK_SEGMENT_WORKER_METHOD}
)

_WORKER_CLASS_BY_METHOD = MappingProxyType(
    {
        "run_single_simulation_us": "SimulationWorkerUS",
        "run_single_simulation_uk": "SimulationWorkerUK",
        SEGMENT_WORKER_METHOD: SEGMENT_WORKER_CLASS,
        UK_SEGMENT_WORKER_METHOD: UK_SEGMENT_WORKER_CLASS,
    }
)


def worker_class_name(method_name: str) -> str | None:
    """Return the Modal class whose method ``method_name`` is, or None.

    None means ``method_name`` is no simulation worker's method: the v2
    application defines its coordinator as a plain function, and its household
    calculations' classes are named by ``household_worker_class_name`` in
    ``household_execution``.
    """
    return _WORKER_CLASS_BY_METHOD.get(method_name)
