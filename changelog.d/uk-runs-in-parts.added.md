API v2 calculates a UK-wide simulation in parts, on each UK dataset with
parts listed, as it calculates a whole-US simulation in groups of states: each
part runs on the new `SimulationSegmentWorkerUK` class, and a report
calculates the household income and wealth tenths and relative poverty again
over all households after the merge, so its figures equal a whole run's.
Nations, constituencies, local authorities and reforms of parameters the UK
model totals over everyone keep running whole. A part is calculated only on
data whose every household carries the UK totals of corporate sector wealth
and consumption (and, for a part of regions, one of the 12 regions), and fails
otherwise, so the prebuilt cache build stops on a release without them. API
v2's prebuilt cache holds
each part's current-law result, and the UK simulation worker's time limit
rises from 3,000 to 4,800 seconds. Each deployment's step that takes the
worker classes' memory snapshots also calls the UK part class six times (24
calls, about $0.78 at list price), and now waits up to 3,600 seconds, the
part classes' time limit, instead of 3,000.
