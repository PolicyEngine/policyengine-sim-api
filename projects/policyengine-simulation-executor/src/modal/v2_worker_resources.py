"""CPU, memory, time and container limits of the v2 app's workers.

``src/modal/v2_app.py`` gives each simulation worker class and each
household class these settings together with its image and secrets.
"""

from __future__ import annotations

from typing import Any

from policyengine_simulation_executor.worker_timeouts import (
    HOUSEHOLD_FUNCTION_TIMEOUT_SECONDS,
    UK_SEGMENT_TIMEOUT_SECONDS,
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
# A part of a UK-wide simulation calculated in parts, in its own container
# pool: one core and the US segment's container limit. Its memory is the
# largest part's peak on either dataset (4,440 MiB, a local-area part in task
# 4.3 · 1a; 3,472 MiB on the UK-wide dataset in 4.3 · 1; model loading and the
# warm-up calculation included), with a quarter more, rounded up to a
# multiple of 4,096 MiB. A local-area report starts 40 part containers for
# each side calculated in parts, so 1,000 holds several reports at once.
UK_SEGMENT_WORKER_RESOURCES: dict[str, Any] = {
    "cpu": 1.0,
    "memory": 8192,
    "timeout": UK_SEGMENT_TIMEOUT_SECONDS,
    "retries": 0,
    "max_containers": 1000,
}
US_SIMULATION_WORKER_RESOURCES: dict[str, Any] = {
    "cpu": 8.0,
    # 72 GiB, as ``SimulationWorker`` in src/modal/app.py: a state or
    # congressional district run for a year without prebuilt files prepares
    # that year for the whole US local-area dataset. Memory is a request, not
    # a limit.
    "memory": 73728,
    "timeout": US_SIMULATION_TIMEOUT_SECONDS,
    "retries": 0,
    # Both simulations of every coordinator call that may run at once. The
    # simulation runs and cliff calculations the simulation service starts
    # directly share the same containers.
    "max_containers": 236,
}
UK_SIMULATION_WORKER_RESOURCES: dict[str, Any] = {
    **US_SIMULATION_WORKER_RESOURCES,
    "memory": 32768,
    "timeout": UK_SIMULATION_TIMEOUT_SECONDS,
}
# A household call holds one country model and a simulation of the household,
# under one policy, at every axis point; a household report run's call
# calculates its baseline and then its reform, which the simulation service
# builds without axes, and an extra calculation's call calculates one side's
# household, with or without axes. Each container reserves 4 GiB and may use
# up to 16 GiB before Modal stops it, so a large household calculated with
# every variable at many axis points still fits. The timeout
# (worker_timeouts.HOUSEHOLD_FUNCTION_TIMEOUT_SECONDS) is three times the
# 300-second request timeout of API v1; a household report run's two
# calculations, as the simulation service builds them without axes, take a
# small part of it. A report run's call may also wait, until two minutes
# before it, for a side another call holds (HOUSEHOLD_SIDE_WAIT_SECONDS),
# holding one of these containers meanwhile.
HOUSEHOLD_WORKER_RESOURCES: dict[str, Any] = {
    "cpu": 2.0,
    "memory": (4096, 16384),
    "timeout": HOUSEHOLD_FUNCTION_TIMEOUT_SECONDS,
    "retries": 0,
    "max_containers": 20,
}
