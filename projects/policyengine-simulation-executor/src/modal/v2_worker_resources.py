"""CPU, memory, time and container limits of the v2 app's simulation workers.

``src/modal/v2_app.py`` gives each simulation worker class these settings
together with its image and secrets.
"""

from __future__ import annotations

from typing import Any

from policyengine_simulation_executor.stage12_timeouts import (
    UK_SIMULATION_TIMEOUT_SECONDS,
    US_SEGMENT_TIMEOUT_SECONDS,
    US_SIMULATION_TIMEOUT_SECONDS,
)

SEGMENT_WORKER_RESOURCES: dict[str, Any] = {
    # A segment calculates one region group in one process, which keeps about
    # one core busy; Modal lets a container use free cores beyond its request.
    # Memory is a request, not a limit: production segments reached 8.6 GiB in
    # a container that calculated several years without a prebuilt year file
    # and baseline.
    "cpu": 1.0,
    "memory": 12288,
    "timeout": US_SEGMENT_TIMEOUT_SECONDS,
    "retries": 0,
    # 50 split US simulation calls at once, 20 region groups each, from
    # reports, direct runs and cliff calculations alike: the segments of 25
    # US national reports when nothing else is split. A segment queued
    # behind this limit counts against its simulation worker's timeout.
    "max_containers": 1000,
}
US_SIMULATION_WORKER_RESOURCES: dict[str, Any] = {
    "cpu": 8.0,
    "memory": 32768,
    "timeout": US_SIMULATION_TIMEOUT_SECONDS,
    "retries": 0,
    # Both simulations of every coordinator call that may run at once. The
    # simulation runs and cliff calculations the simulation service starts
    # directly share the same containers.
    "max_containers": 200,
}
UK_SIMULATION_WORKER_RESOURCES: dict[str, Any] = {
    **US_SIMULATION_WORKER_RESOURCES,
    "timeout": UK_SIMULATION_TIMEOUT_SECONDS,
}
