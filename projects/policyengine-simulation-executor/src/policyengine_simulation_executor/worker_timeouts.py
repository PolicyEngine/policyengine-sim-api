"""Modal timeouts and waits shared by the API v2 app and report coordinator.

It also holds the request timeout and retry deadline of API v2's artifact
writes (``artifact_store.ArtifactStore.upload_bytes``), from which the Modal
timeouts that must hold those writes are built. This module has no imports,
so the Modal app declaration can read it without loading the API v2
runtime.
"""

# How long an API v2 artifact write (``artifact_store.ArtifactStore.
# upload_bytes``) gives each HTTP request, and how long it keeps starting new
# ones (issue #1145, which has the production evidence). Simulation output
# files were about 6.5 MB for a US national run on the national build of
# 57,240 households, 8.3 MB for a UK national run and 17.9 MB for US local
# areas. With the storage library's defaults, 60 s
# per request and no new request after 120 s, a write survived one request
# that stopped making progress but not two, and two reform workers failed
# that way.
#
# 120 s sends the 17.9 MB file at 150 KB/s; the slowest production write
# without a stalled request sent 8.3 MB at 332 KB/s. The library checks the
# deadline only before it starts another request, so 420 s allows four
# requests. urllib3 applies a timeout pair's connect value while it sends the
# request body, so the timeout is one value; the storage library types it as
# int.
UPLOAD_REQUEST_TIMEOUT_SECONDS = 120
UPLOAD_RETRY_DEADLINE_SECONDS = 420

# The longest a write of up to 8 MiB, sent in one request, takes when every
# request stalls while sending its file, as in both production failures: the
# last request starts by the deadline and runs its whole timeout (420 s +
# 120 s; the library's defaults gave 120 s + 60 s). A request can also take
# longer when it stalls while connecting or waiting for its response, which
# urllib3 gives the timeout again.
ARTIFACT_WRITE_SECONDS = UPLOAD_RETRY_DEADLINE_SECONDS + UPLOAD_REQUEST_TIMEOUT_SECONDS

# A larger file, a resumable upload, takes twice that, since its opening
# request and its file request each get the deadline: 2 x 540 s = 1,080 s.
# US workers write one: unsegmented US workers for US local areas, and the
# segmented US workers for US national runs, whose output files are over
# 8 MiB (about 11 MB) with the national build of about 100,000 households.
RESUMABLE_ARTIFACT_WRITE_SECONDS = 2 * ARTIFACT_WRITE_SECONDS

# Modal timeout of one region-group call of a segmented US simulation.
US_SEGMENT_TIMEOUT_SECONDS = 3_600

# Modal timeout of one part of a UK-wide simulation calculated in parts: the
# US region-group call's.
UK_SEGMENT_TIMEOUT_SECONDS = US_SEGMENT_TIMEOUT_SECONDS

# Time a segmented US worker keeps for its own work: loading, dispatching its
# region-group calls and merging their results. In production from 2026-11-18
# to 2026-11-29, on the national build of 57,240 households, it took at most
# 59 s, outside the region-group wait and the two write spans (which also hold
# the output file's serialization). Merging grows with the households, so
# measure it again on the larger build.
US_SEGMENTED_WORKER_OWN_WORK_SECONDS = 120

# Modal timeouts of the simulation workers that the report coordinator starts.
# A segmented US worker (US national) writes its input file, starts 20
# region-group calls, merges their results and writes its output file. Its
# output file is a resumable upload; its input file, the planned request, is
# small and sent in one request, but both writes are counted as resumable
# uploads, a deliberate margin of 540 s:
# 3,600 s + 120 s + 2 x 1,080 s = 5,880 s. That holds the worker's own worst
# case when its region-group calls start at once, as they do while at most 50
# split US simulation calls run together, from reports, direct runs and cliff
# calculations alike (`SEGMENT_WORKER_RESOURCES`); beyond that a region-group
# call waits for a free container, and the wait comes out of this time. In a
# report the coordinator's child-wait window (below) opens before the worker
# starts, so the coordinator's setup and the worker's time queued in Modal
# also come out of it. When the region-group calls and both writes take their
# longest, about 600 s are left for them: the 540 s margin, and about 60 s of
# the 120 s above. A UK-wide simulation calculated in parts waits for its
# parts in the same way, so the UK worker's timeout is computed as the US
# one's, from its part timeout and the US worker's own-work allowance, with
# its two writes each sent in one request: 3,600 s + 120 s + 2 x 540 s =
# 4,800 s. (A UK worker's longest whole call from 2026-10-29 to 2026-11-27
# took 421 s.)
US_SIMULATION_TIMEOUT_SECONDS = (
    US_SEGMENT_TIMEOUT_SECONDS
    + US_SEGMENTED_WORKER_OWN_WORK_SECONDS
    + 2 * RESUMABLE_ARTIFACT_WRITE_SECONDS
)
UK_SIMULATION_TIMEOUT_SECONDS = (
    UK_SEGMENT_TIMEOUT_SECONDS
    + US_SEGMENTED_WORKER_OWN_WORK_SECONDS
    + 2 * ARTIFACT_WRITE_SECONDS
)

# One child-wait window opens when `coordinate_report` starts. It covers
# coordinator setup (claiming the report run, starting the workers, output
# planning including the country model load and reading stored outputs) and
# the concurrent wait for both simulations, so setup time shortens the children's
# window instead of the time left after it. The window equals the longest
# simulation worker timeout, so the coordinator only stops waiting for a worker
# early by its own setup time and the time the worker spent queued in Modal.
# The coordinator's last poll never sleeps past the end of the window.
SIMULATION_WAIT_TIMEOUT_SECONDS = max(
    US_SIMULATION_TIMEOUT_SECONDS,
    UK_SIMULATION_TIMEOUT_SECONDS,
)

# Time a coordinator keeps after its child wait to read and validate both
# simulation outputs, aggregate them and record the outcome or failure. It
# writes no file then: the result goes to the result tables. In production
# from 2026-11-18 to 2026-11-29 the reading, validating, aggregating and
# recording took at most 13 s. The two output reads keep the storage
# library's defaults (60 s per request, retries until 120 s), so a read whose
# requests all stall can take about 180 s, longer than this allowance: Modal
# then stops the coordinator, and the stuck-run sweep
# (``run_execution.run_sweep``) fails its report run.
REPORT_FINISHING_OWN_WORK_SECONDS = 120

# 5,880 s + 120 s = 6,000 s.
COORDINATOR_TIMEOUT_SECONDS = (
    SIMULATION_WAIT_TIMEOUT_SECONDS + REPORT_FINISHING_OWN_WORK_SECONDS
)

# The household functions' Modal timeout: three times the Public API's
# 300-second request timeout.
HOUSEHOLD_FUNCTION_TIMEOUT_SECONDS = 900

# Time a household function keeps after its wait window to record its sides
# and its report run. A waited-for side found pending with no call is also
# calculated in it, which a report's calculation without axes fits; no write
# leaves a held run that way today, so the wait handles it only in case.
HOUSEHOLD_FINISHING_SECONDS = 120

# How long a household report run's function waits, from its start, for a
# side another call holds: 900 s - 120 s = 780 s.
HOUSEHOLD_SIDE_WAIT_SECONDS = (
    HOUSEHOLD_FUNCTION_TIMEOUT_SECONDS - HOUSEHOLD_FINISHING_SECONDS
)
