Updated policyengine.py from 6.25.2 to 6.28.10 in the simulation runtime, with policyengine-us 2.177.3, policyengine-uk 3.12.3 and policyengine-core 3.49.22.

A US report's tax revenue figure, and so its budgetary impact, now counts the change in federal employer payroll tax (the employer Social Security, Medicare and federal unemployment taxes) beside the change in `household_tax`. API v2 stores that figure in a budget summary row named `household_tax_and_federal_employer_payroll_tax` instead of `household_tax`, which API v1 reads from PolicyEngine/policyengine-api#4467 on; UK rows are unchanged.

API v2's US simulation worker calls may now take 5,880 seconds instead of 4,800, because with the national build of about 100,000 households a US nationwide output file is over 8 MiB and is sent as a resumable upload; the report coordinator's wait for its workers rises to 5,880 seconds too, and its own time limit to 6,000. API v2's cache build prints each current-law baseline's calculating time.

The 20 groups of states that a US nationwide run is split into were divided again from the household counts of the new national build (103,899 households), and are listed in ascending household count.

The US simulation workers now request 72 GiB of memory instead of 32 GiB: the worker of both countries' API v1 runs (`SimulationWorker`) and API v2's US simulation worker. A state or congressional district run for a year without prebuilt files prepares that year for the whole US local-area dataset, which is larger in this release.

.py 6.28.10, like 6.28.9, names the US datasets `microcosm_us_2024` and `microcosm_us_2024_acs_local` instead of `populace_us_2024` and `populace_us_2024_acs_local`. A re-run of a report or simulation stored on its region's default dataset now asks the requested .py version for that region's default dataset instead of the stored name, so US records stored on an earlier version can still be run again; a record stored on any other dataset still names it and is refused when that version lacks it.

A full household calculation, which adds every variable the household lacks, now leaves out policyengine-uk's nine Universal Credit reclaim variables (`uc_reclaim_earnings` and the others). From policyengine-uk 3.12.0, the model accepts them only for one calendar month and refuses them for a year, even when they're only requested, so every full UK calculation would otherwise fail. No other policyengine-uk variable reads them, and a full calculation only requested them, so every other figure is unchanged; the response just doesn't list them.
