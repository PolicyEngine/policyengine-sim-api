API v2 calculates a UK-wide simulation in groups of constituencies, as it
calculates a whole-US simulation in groups of states: 20 groups on the UK-wide
dataset and 40 on the local-area dataset. Each part runs on the new
`SimulationSegmentWorkerUK` class (1 CPU, 8,192 MiB), and a report calculates
the household income and wealth tenths and relative poverty again over all
households after the merge, so its figures equal a whole run's. Nations,
constituencies, local authorities and reforms of parameters the UK model
totals over everyone keep running whole. A part is calculated only on data
that carries what the split relies on, and fails otherwise, so the prebuilt
cache build stops on a release without it: the UK totals of corporate sector
wealth and consumption on every household, the stored
`attends_private_school` and `months_since_last_birthday`, households in
ascending `household_id`, and a constituency one of the parts names on every
household. API v2's prebuilt cache holds each part's current-law result, a
part's index may now run up to 39 (a whole-US run keeps 20 parts), and
the UK simulation worker's time limit rises from 3,000 to 4,800 seconds. Each
deployment's step that takes the worker classes' memory snapshots also calls
the UK part class six times (24 calls, about $0.76 at list price), and now
waits up to 3,600 seconds, the part classes' time limit, instead of 3,000.
