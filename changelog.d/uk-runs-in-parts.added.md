API v2 calculates a UK-wide simulation in parts, on each UK dataset with
parts listed, as it calculates a whole-US simulation in groups of states: each
part runs on the new `SimulationSegmentWorkerUK` class, and a report
calculates the household income and wealth tenths and relative poverty again
over all households after the merge, so its figures equal a whole run's.
Nations, constituencies, local authorities and reforms of parameters the UK
model totals over everyone keep running whole. API v2's prebuilt cache holds
each part's current-law result, and the UK simulation worker's time limit
rises from 3,000 to 4,800 seconds.
