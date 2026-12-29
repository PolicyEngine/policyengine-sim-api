# Changelog

Each section lists what one release of the simulation API changed, newest
first. After each merge to `main`, the versioning job in
`.github/workflows/simulation-deploy.yml` raises `VERSION` and writes the
release's section from the fragments in `changelog.d/`, and its commit is
the one that deploys. To describe a change, add a fragment to your pull
request instead of editing this file: see
`docs/engineering/skills/github-prs.md#changelog-fragments`.

<!-- towncrier release notes start -->

## [0.48.1] - 2026-12-29

### Fixed

- Full household calculations and reports now leave blank inputs out of the calculation. The answer still shows those inputs, including amounts the model carries forward from earlier years. US marginal tax rates now also count a household's pay, self-employment income and long-term capital gains when a request lists only some variables. Charts of household reports are calculated again the next time somebody opens them.


## [0.48.0] - 2026-12-28

### Added

- Added `policyengine-simulation-output-files`, a small library that holds the layout and the decoder of the simulation output files API v2's workers write. Each release publishes it to PyPI, at the version of the generated client, so that API v1 can read the files on its own Python. The files don't change.


## [0.47.6] - 2026-12-27

### Changed

- Updated policyengine.py from 6.25.2 to 6.25.3 in the simulation runtime.


## [0.47.5] - 2026-12-25

### Changed

- A US state or congressional-district report in a year without files prepared
  at deployment now reads only that state's households. Each deployment's US
  precompute splits the US local-area dataset once into one source file per
  state (`state-sources/1/us/<dataset SHA-256>/<STATE>.h5`), and both the
  precompute and the workers prepare a state's year file from its own source
  file. Before, the worker opened the whole 9.8 GB dataset, which took more
  memory than it reserves. The US worker images name the bucket in
  `US_STATE_SOURCE_BUCKET`. A missing or altered source file fails the run with
  an error that names the state. Results don't change.


## [0.47.4] - 2026-12-25

### Changed

- Each deployment now prepares current-law results and year files for 2028 and
  2029 as well, so US reports for 2028 and 2029 and UK reports for 2029 read
  files prepared at deployment instead of calculating them. The US precompute
  builds 2026, 2027, 2025, 2028 and 2029, in that order (100 state-group
  baselines and 105 national files in API v2's cache), and the UK builds 2026
  to 2029. Release validation no longer reads the counts in the US worker's
  cache report: it compares only the cache manifest digest with the one the
  deployment built, as for the UK worker. The v2 version manifest's new entries
  hold no cache (`"cache": null`), because the manifest readers already released
  accept only a US cache of three years.


## [0.47.3] - 2026-12-24

### Changed

- Returned the simulation service to policyengine.py 6.25.2 (policyengine-us 2.2.3, policyengine-uk 3.0.1, policyengine-core 3.43.0), the version API v1 runs on. This undoes the update to 6.28.10, whose deployment failed in staging and never reached production. The workers' memory, the time limits and the US state groups go back to their earlier values, and the US tax row is `household_tax` again, without the three federal employer payroll taxes.


## [0.47.2] - 2026-12-23

### Changed

- Updated policyengine.py from 6.25.2 to 6.28.10 in the simulation runtime, with policyengine-us 2.177.3, policyengine-uk 3.12.3 and policyengine-core 3.49.22.

  A US report's tax revenue figure, and so its budgetary impact, now counts the change in federal employer payroll tax (the employer Social Security, Medicare and federal unemployment taxes) beside the change in `household_tax`. API v2 stores that figure in a budget summary row named `household_tax_and_federal_employer_payroll_tax` instead of `household_tax`, which API v1 reads from PolicyEngine/policyengine-api#4467 on; UK rows are unchanged.

  API v2's US simulation worker calls may now take 5,880 seconds instead of 4,800, because with the national build of about 100,000 households a US nationwide output file is over 8 MiB and is sent as a resumable upload; the report coordinator's wait for its workers rises to 5,880 seconds too, and its own time limit to 6,000. API v2's cache build prints each current-law baseline's calculating time.

  The 20 groups of states that a US nationwide run is split into were divided again from the household counts of the new national build (103,899 households), and are listed in ascending household count.

  The US simulation workers now request 72 GiB of memory instead of 32 GiB: the worker of both countries' API v1 runs (`SimulationWorker`) and API v2's US simulation worker. A state or congressional district run for a year without prebuilt files prepares that year for the whole US local-area dataset, which is larger in this release.

  .py 6.28.10, like 6.28.9, names the US datasets `microcosm_us_2024` and `microcosm_us_2024_acs_local` instead of `populace_us_2024` and `populace_us_2024_acs_local`. A re-run of a report or simulation stored on its region's default dataset now asks the requested .py version for that region's default dataset instead of the stored name, so US records stored on an earlier version can still be run again; a record stored on any other dataset still names it and is refused when that version lacks it.

  A full household calculation, which adds every variable the household lacks, now leaves out policyengine-uk's nine Universal Credit reclaim variables (`uc_reclaim_earnings` and the others). From policyengine-uk 3.12.0, the model accepts them only for one calendar month and refuses them for a year, even when they're only requested, so every full UK calculation would otherwise fail. No other policyengine-uk variable reads them, and a full calculation only requested them, so every other figure is unchanged; the response just doesn't list them.


## [0.47.1] - 2026-12-23

### Fixed

- Household calculations report a clear input error when a number input is given text that isn't a number.


## [0.47.0] - 2026-12-22

### Added

- API v2 calculates a UK-wide simulation in groups of constituencies, as it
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


## [0.46.5] - 2026-12-22

### Changed

- API v2's code that splits a national simulation into parts reads the parts, their region types, the parameters whose reforms are never split and the columns a national report recalculates from tables keyed by country, which hold only the US, so US runs split and merge as before. A merge of parts keeps the UK local authority boundary record the parts share.


## [0.46.4] - 2026-12-21

### Fixed

- The rollback workflow, `simulation-rollback.yml`, can finish a rollback that uses `deploy_run_id` or `policyengine_version`. Google Cloud's login rule refused that workflow file, so such a run would have changed Modal routing and then failed before it moved Cloud Run traffic or checked the result. The rule now accepts the file, and the workflow signs in to Google Cloud and reads the stable service before it changes anything, so a run that can't sign in stops with routing as it was. While that login fails, only `resolve_pending_publication` still works.


## [0.46.3] - 2026-12-21

### Fixed

- API v2 calculates a whole-US report with labour supply dynamics in the 20 parts it uses for every other whole-US report, and the cliffs of its simulations too, so the report finishes instead of stopping after 4,800 seconds. A US baseline that sets only labour supply dynamics reads the stored current-law baselines where they exist, with zero responses, because the US model measures each response against current law. The labour supply figures by income tenth of a whole-US report rank households over the whole country; other figures by income tenth already did. UK reports don't change.


## [0.46.2] - 2026-12-18

### Changed

- API v2's economy workers take new names for their settings, secrets, logs and prepared files. A deployment reads the GitHub Actions variables `V2_RUN_INPUT_BUCKET`, `V2_PREBUILT_CACHE_BUCKET`, `V2_WORKER_GCP_CREDENTIALS_SECRET_NAME` and `V2_WORKER_SERVICE_ACCOUNT` in place of the earlier ones, fills the Modal secrets `policyengine-v2-worker-buckets` and `policyengine-v2-worker-gcp-credentials`, and builds the prepared datasets and baselines again, once, in the new bucket, under keys whose schemas are `dataset-1`, `state-dataset-1`, `baseline-1` and `manifest-1`. The workers log as `policyengine-v2-economy-coordinator`, `-us-worker`, `-uk-worker` and `-us-segment-worker`, with operations named `v2_economy_*`, `runner_name` `v2`, and new names for the exceptions they raise. A report run's planned inputs are written under `run-inputs/`. The call context of a v2 function no longer accepts `production_function_call_id`, which nothing sends any more. Workers of .py versions deployed earlier keep their names until they are removed.


## [0.46.1] - 2026-12-18

### Changed

- Removed the rule that forbade agents to merge a pull request with `gh pr merge --admin` or GitHub's option to bypass rules. GitHub's own branch rules don't change.
- Name API v2's worker modules, classes, functions, scripts, workflow jobs and rules after what they do, and move the workers' database stores into `policyengine-simulation-persistence`.


## [0.46.0] - 2026-12-18

### Removed

- Removed the comparison of API v1 society-wide results with API v2's workers: the simulation service no longer starts a second calculation after `POST /simulate/economy/comparison`, the operator routes `POST` and `GET /internal/stage12/reports` and their `stage12:operate` permission are gone, the service no longer reads any `STAGE12_*` setting, and neither the service, the workers nor the deployment reads the comparison's database login. API v2's report coordinator now has a Modal timeout of 4,920 seconds instead of 6,900.


## [0.45.1] - 2026-12-16

### Fixed

- API v2 household calculations return policyengine-uk enum values, such as `tenure_type` or `region`, as their member names instead of null, without and with axes, and with axes no longer add an "Unable to calculate" warning for them. The household function now reads every value with policyengine-core's `decode_enums=True` and no longer decodes enum codes itself. A number given for an enum input that is outside the enum's codes comes back as `"unknown"` wherever it is calculated. Results stored before this release keep their nulls.


## [0.45.0] - 2026-12-16

### Added

- Each deployment of API v2's workers now calls the new `describe_container_start` method six times on each of `SimulationWorkerUS`, `SimulationWorkerUK` and `SimulationSegmentWorkerUS`, all at once, so Modal starts their containers and takes their memory snapshots before the first report. The deployment fails when a call fails, doesn't answer within 3,000 seconds, answers in another form or names a .py version other than the bundle's.

### Changed

- An API v2 budget-window report now runs up to 10 years at once, where it ran 4: the request starts up to the first 10 years, and each year's coordinator starts any years still waiting when it begins, as well as when its year ends. API v2's report coordinator may run 118 calls at once, where it ran 100, and each of API v2's simulation workers 236, where it ran 200.


## [0.44.1] - 2026-12-15

### Changed

- An API v2 report run's coordinator now starts the workers of its simulation runs before it loads the country model to plan the report, instead of after. Each worker is given its simulation without an output plan and plans its own outputs, as a worker started by the simulation service already does. A report run whose planning or reuse check fails leaves the workers it started to finish their simulation runs, which later report runs reuse.


## [0.44.0] - 2026-12-14

### Added

- - The simulation service's API v2 routes (`POST /reports`, `/reports/without-run`, `/simulations`, `/household-calculations`, both re-run routes and a report run's household calculations) take `policyengine_version` and `country_package_version`. A request naming them runs on that .py version's worker, and one no worker has is refused with 400 `unknown_policyengine_version` or `country_package_version_mismatch`. Without them, a request runs on the v2 version manifest's default as before. `POST /simulations/{simulation_id}/runs` now takes an optional body for them.

### Changed

- - After a deployment of a newer .py version, the app of the version before it keeps its household containers and its finished inline household jobs, since API v1 is normally on that version until it is upgraded. Production therefore keeps four household containers running instead of two.


## [0.43.1] - 2026-12-14

### Changed

- Updated policyengine.py from 6.20.5 to 6.25.2 in the simulation runtime, which moves policyengine-core from 3.34.10 to 3.43.0, policyengine-us from 2.2.2 to 2.2.3 and policyengine-uk from 2.179.2 to 3.0.1. From 6.21.0, .py records in each US year file the source dataset and package versions it was built from, and refuses a year file whose record is missing or different; the level handlers' check of a prebuilt year file now compares that record as .py does, so a run never reads a prebuilt file that .py would then refuse, and the state files a precompute builds keep their source file's record. From 6.25.1, .py also rebuilds a UK year file that lacks policyengine-uk's ISA income record for its tables, or for the data year's tables it holds, and refuses to load one; the level handlers' check of a prebuilt UK year file now checks those records after the data year, as .py does, so a UK run never reads a prebuilt file that .py would rebuild. .py 6.21.0 also reuses a saved or cached US output only for a run with the same inputs, reforms, scope, output columns and package versions; a precomputed US baseline asks for the same columns as an ordinary report's current-law baseline, so it is still reused. From 6.21.0, .py's US model also certifies its data at its first data lookup rather than when imported, which hashes the installed policyengine-us package's parameters, variables, entities, system and programs files (12,259 files in policyengine-us 2.2.3); the workers' start-up preload now certifies it before Modal's memory snapshot, as the import did, so a restored container's first US call doesn't take that time. A stored baseline that .py refuses is now reported as `incomplete`, not `miss`, in API v1's `baseline_artifact` outcome and API v2's cache outcome. Ordinary US national reports run split into groups of states and lose no reuse. On API v1, US national reports that run unsplit (those with cliff impacts, with a labour-supply response, or with `segmented: false`) share one baseline per worker, and .py now reuses it only for a report asking for exactly the same output columns, where 6.20.5 also reused a baseline with more columns: a worker keeps the first column set it calculated in memory, until .py's in-process cache, which holds 100 simulations, removes it, and the last one on disk, and calculates the national baseline again for an unsplit report whose columns match neither. API v1's single-state reports on the state-level dataset also share one baseline per state, the precomputed one: a single-state report with cliff impacts or a labour-supply response calculates that state's baseline again, as under 6.20.5, but then saves it over the precomputed file in its worker, and the worker's next ordinary report for that state calculates the baseline again too, where 6.20.5 reused the baseline with more columns. API v2 gives an unsplit national baseline no shared ID, and includes the hash of a run's output plan, which lists its output columns, in a state baseline's ID, before and after this change. The release brings .py's other changes since 6.20.5, among them new certified UK national datasets, Microcosm UK 2024-25 builds `uk-frs-calibration-attempt-20261203T195135Z-6608c43f` (6.22.0) and `uk-frs-calibration-attempt-20261211T015746Z-e735f9c8` (6.25.1), which change UK national results, a corrected survey-weighted Gini coefficient (6.20.7) and changed quantile-group assignment and group-to-group `map_to_entity` division (6.23.1). policyengine-core 3.43.0 brings core 3.37's faster calculations (plain arrays inside formulas, and parameter children built when first read) and builds a reform simulation's current-law copy when it is first read rather than during construction; policyengine-us 2.2.3 builds a reform's tax-benefit system from the already-built current-law system. policyengine-uk 2.180.0 to 3.0.1 add Welsh and Scottish policies and fix several UK benefit rules, which change some UK results, and from 3.0.0 refuse a UK dataset whose identifier columns are malformed or differ between years. Loading the US or UK model with any other model or core version than those its data certificates name now raises an error, so the image's lock must keep the versions .py 6.25.2 pins. Results already stored for 6.20.5 are not recalculated. API v2's new reports, re-runs and household calculations run on the version this deployment makes the v2 default, but need API v1's catalog for that version, which API v1 publishes when it deploys it: until then API v2 refuses them with `unknown_catalog_version`. API v1 sends its own .py version with each request, so its reports move when API v1 raises its own pin.


## [0.43.0] - 2026-12-11

### Removed

- Removed the plain `calculate_household_us` and `calculate_household_uk` functions from the API v2 app. Household calculations exist only as methods of `HouseholdWorkerUS` and `HouseholdWorkerUK`, and the simulation service starts them only through those classes, with no fallback to a plain function. An API v2 app deployed before the classes can no longer serve household calculations, so household calculations stop whenever the default names such an app: for example an older .py version's app the default is moved back to by hand, or the default's own app redeployed in place from a commit before the classes. The deploy step that sets household container minimums still changes such an app's plain functions by name.


## [0.42.0] - 2026-12-11

### Added

- Added the UK year files and UK-wide current-law baselines to API v2's report runtime cache, so UK-wide current-law reports, local-area ones included, load the precomputed baseline instead of computing it; the UK worker also runs a warm-up calculation before its memory snapshot.


## [0.41.0] - 2026-12-11

### Added

- Each call of API v2's household calculations, `HouseholdWorkerUS.calculate_household_us` and `HouseholdWorkerUK.calculate_household_uk`, and of the plain functions kept for callers on older code, now carries `container_start` (`restored_from_snapshot`, `took_snapshot` or `no_snapshot`) and `container_call_number` on its operation log record and span, as the v2 app's simulation workers' calls do.

### Changed

- API v2's household calculations now run as methods of one Modal class per country, whose containers start from a memory snapshot taken with the country's household model loaded and one current-law calculation run, so a new household container no longer loads the model in its first call. The simulation service, the deploy's release validation and its household container step use the classes. The plain household functions stay, keeping no container running, for callers deployed before the classes.


## [0.40.1] - 2026-12-11

### Changed

- The v2 household functions read the variable, entity and parameter lists and each reform parameter's value type from the tax-benefit system the country package builds when it is imported (`<package>.system.system`), instead of building a second one, so a new US household container answers about 12 s sooner and holds about 0.45 GiB less. A country package without that system fails each household call with a `LookupError` naming where it was looked for.


## [0.40.0] - 2026-12-10

### Added

- A UK-wide local-area breakdown's current-law baseline now has a fixed ID on the dense local-area dataset's year file. The precompute computes it for each UK year it prebuilds, so breakdown runs load that baseline instead of computing it, and each UK-wide current-law breakdown records whether it loaded the baseline (`baseline_artifact`). One-nation breakdowns, single constituency and local-authority runs, and custom baselines still compute their own.


## [0.39.1] - 2026-12-10

### Changed

- The UK precompute now also builds the dense dataset's year files (the dataset the bundle routes constituency and local-authority regions to) for each UK year, and the deploy puts them in the image, so local-area breakdowns and single constituency and local-authority runs read them instead of downloading the dense dataset and building its year file on a new container. Such runs record `baked_local_area` as their `dataset_source`, and local-area breakdowns now record `dataset_source` as single-region runs do.


## [0.39.0] - 2026-12-10

### Added

- Precomputed the UK-wide current-law baseline for each UK precompute year, so UK-wide current-law reports load it instead of computing it.


## [0.38.0] - 2026-12-09

### Added

- Current-law single-state runs on the ACS-local dataset now get a fixed API v2 cache ID, keyed on their state's year file, and the API v2 cache precomputes their baselines for each precomputed year (2026, 2027 and 2025) and includes them in the API v2 worker image beside each state's year file, so these runs load their baseline instead of computing it.


## [0.37.0] - 2026-12-09

### Added

- The run_simulation app's image now holds a precomputed current-law baseline for each of the 50 states and DC in each precomputed year (2026, 2027 and 2025), built by the deploy's artifact precompute on each state's ACS-local year file, so current-law single-state runs on that dataset, including the 51 state runs behind the nationwide district map, load their baseline instead of computing it.

### Changed

- The executor image now holds the UK default dataset's year files for 2026, 2027 and 2028, built by a UK precompute step after the US one in each deploy, so UK-wide, group-of-nations and nation runs read them instead of building them on a new container. The deploy reads the UK manifest from `POLICYENGINE_UK_MANIFEST_DIGEST`, and the `deployed/<environment>.json` marker records it as `uk_manifest_digest`.


## [0.36.1] - 2026-12-09

### Changed

- A current-law, economy-wide single-state run on the state-level dataset (ACS-local) now gives its baseline a fixed simulation ID, built from that state's year file, as nationwide and group-of-states runs already do. A later run for the same state and year in the same container reuses the baseline after checking its columns and SPM record, and a precomputed state baseline baked into the image will be found by that ID. Results are unchanged; congressional-district runs keep random IDs.


## [0.36.0] - 2026-12-07

### Added

- A household report's create and re-run may list the `variables` its runs calculate; each new simulation run records the list, sorted, in `household_run_variables`, and the household function calculates each side with its run's list. `POST /reports/{report_id}/runs/{report_run_id}/household-calculations` finds or starts an extra calculation of other variables, or across axes, of each side's run on the current versions, in `household_run_calculations`; identical requests share one, the stuck-run sweep covers them, and a failed run's is refused with 409 until the report is re-run. A `variables` list that is empty, repeats a name or has a name with a NUL character is refused with 422, as is a `variables` list on `POST /reports/without-run`, which creates no run to record it. `policyengine-api-simulation-client` gains the route and the `variables` fields.


## [0.35.1] - 2026-12-07

### Changed

- API v2 runs as many reports at once as API v1: the Modal report coordinator allows 100 containers, up from 25, and each country's simulation worker 200, up from 50. A US nationwide report's congressional district map, which runs one report per state, fits beside other reports. Until the comparison path is removed, the comparison reports started for API v1 requests also use the coordinator's containers. The US region-group workers keep their 1,000, room for 50 split US simulation calls at once: beyond that, a region-group call waits for a free container, and the wait comes out of its simulation worker's timeout.


## [0.35.0] - 2026-12-04

### Added

- API v2's report coordinator now names each report's country, region, breakdown, scope, simulation year and report type on its run record, with the Modal app and the .py version serving it, under the attribute names API v1's run records use. The simulation service names each year of a budget window `budget_window_year` in the coordinator's request, as API v1's budget-window batch does, and later years carry it.


## [0.34.4] - 2026-12-04

### Changed

- Sim's model of `reports` declares `type` as required, with API v1's check `ck_reports_type`: a report's type is `economy`, `household` or `budget_window`, `household` exactly when it names a household and `budget_window` exactly when it has a window size. The API v1 commit the models are compared with moves to the one that adds them.


## [0.34.3] - 2026-12-04

### Changed

- A budget window's report is stored with type `budget_window` in `reports.type` (it was `economy`), and a re-run reads a report's kind from its type alone. A report whose type disagrees with its window size or household, such as a budget window stored as `economy` before this change, is refused with 409 `rerun_not_supported` until API v1's migration rewrites its type. Report definition keys are unchanged.


## [0.34.2] - 2026-12-03

### Changed

- API v2 runs at most four years of a budget window at once instead of five: the simulation service starts up to a new window's first four years, and each year's coordinator, when its year ends, starts the earliest waiting years until four are under way (running, or started and not yet running). The container limits of API v2's Modal functions are unchanged, so they now have room for three windows at four years each beside 13 other reports.

### Fixed

- Each year of a US nationwide budget window now splits by region group under the same rule as a single-year request, instead of running in one container, and at most 4 such years run at once. State, UK, labour-supply-reform and `segmented: false` windows still run each year in one container, with the number of years at once that the request asks for.


## [0.34.1] - 2026-12-03

### Changed

- API v2's household calculation functions keep one observability runtime for each Modal container instead of building one for each call and waiting for its logs, spans and metrics to be sent before answering, which took about 2.8 s of a warm US calculation.
- In production, the API v2 simulation app's household calculation functions (`calculate_household_us` and `calculate_household_uk`) keep one container running at all times, so a household calculation after a quiet period doesn't wait for a container to start, and extra containers stop after ten idle minutes instead of one; staging keeps none, as before. After each deploy moves the v2 default, a new deploy job sets the default's household functions to that minimum and every other deployed v2 app's to 0, so only the default's containers keep running (about $92 a month per container at list price).


## [0.34.0] - 2026-12-03

### Added

- Every `run_simulation` log record names its report type in the attribute `report_type`: `budget_window_year` for a year that a budget-window batch starts, and `single_year` for any other request. The children of a segmented run copy it into their records.


## [0.33.3] - 2026-12-03

### Changed

- Updated policyengine.py from 6.20.4 to 6.20.5 in the simulation runtime. 6.20.5 lists every column it stores from a US dataset in the simulation's `input_variables`. policyengine-us's `marginal_tax_rate` recalculates each household's net income in copies of the simulation that keep only those inputs, so until now the copies lost each household's age, location, Social Security and other dataset inputs, and US cliff gaps and cliff shares counted the income they lost as cliffs: a retiree in Wake County, North Carolina, with $15,000 of earnings and $24,000 of Social Security in 2026 got a cliff gap of $22,644.95 instead of $0. US labor-supply and capital-gains responses, whose measurements use the same kind of copies, may change too. Results already stored for 6.20.4 are not recalculated. API v2's new reports, re-runs and household calculations run on the version this deployment makes the v2 default, but need API v1's catalog for that version, which API v1 publishes when it deploys 6.20.5: until then API v2 refuses them with `unknown_catalog_version`. API v1 sends its own .py version with each request, so its reports move to 6.20.5 when API v1 raises its own pin.


## [0.33.2] - 2026-12-02

### Changed

- The simulation service's model of `report_runs` declares the unique constraint `uq_report_runs_id_report` on `(id, report_id)`, which API v1 adds as the target of a saved report's key to its current run. The service reads and writes report runs as before.

### Fixed

- The UK budget headline now totals the government's accounts instead of `household_tax` and `household_benefits`. Its tax is `gov_tax`, which counts employer National Insurance: a cut in the employer NI rate showed as a saving because `household_tax` saw only the extra tax on the higher pay the model passes the cut into. Its spending is `household_benefits` plus the two terms the model's `gov_spending` adds to it, the Lifetime ISA bonus and `other_public_spending_budget_change`. UK reports store their tax and benefit budget rows as `gov_tax` and `gov_spending`.


## [0.33.1] - 2026-12-02

### Fixed

- A job's `policyengine_bundle` now names the dataset its region loads. US state and congressional-district runs, and UK constituency, local-authority and local-area breakdown runs, used to be labelled with the national default dataset although they ran on the ACS-local or local-area dataset. Their `dataset` and `dataset_sha256` now give that dataset's URI and its own digest. `data_version` is the one the run's result reports: the dataset's own release revision for a US state or district run and a UK local-area breakdown, and the release's data version for a single UK constituency or local authority, as the worker and Stage 12 report it since #1161. The routing publisher records the dataset each region type loads, and refuses to declare the local-area breakdown unless constituency and local-authority regions record the dataset a breakdown loads, so the fix applies to apps published from this release on; requests to older apps still report the default dataset.


## [0.33.0] - 2026-12-02

### Added

- `POST /household-calculations` takes `variables`, a list of the variables to calculate, for a stored household or one given in the request. The household function adds each listed variable for the calculation year wherever the household has no value for it in that year, and keeps every value the household gives. This is an alternative to `add_missing_variables`, which calculates every variable and can't be sent together with `variables`.


## [0.32.1] - 2026-12-01

### Changed

- Updated policyengine.py from 6.20.0 to 6.20.4 in the simulation runtime. 6.20.4 ranks households with equal incomes in the order of their rows when it calculates the Gini coefficient and the top 10% and top 1% income shares, so the same rows give the same values on every host. numpy's default sort, used before, puts equal values in an order that depends on the CPU, so the same UK report could give different top shares on different hosts: in one check of 20 UK values they moved by up to 9.8e-5 relative. The update also brings in .py 6.20.1 to 6.20.3: policyengine-uk 2.179.2 (from 2.174.1), policyengine-core 3.34.10 (from 3.33.3) and newly certified UK national and local-area datasets, so UK results change. A UK national report's data version becomes `uk-frs-calibration-attempt-20261122T100732Z-b891aa69`, and the UK datasets' revisions are Hugging Face commit hashes instead of tag names. policyengine-us and the US data are unchanged, but policyengine-core's reform and caching fixes apply to US simulations too. API v1 sends its own .py version with each request, so its reports move to 6.20.4 only when API v1 raises its own pin.


## [0.32.0] - 2026-12-01

### Added

- Added `POST /reports/without-run`, which finds or creates an economy, budget-window or household report and its simulations by the keys `POST /reports` uses, without creating a run or starting a calculation, for API v1's one-time migration of saved reports. `POST /reports/{report_id}/runs` now gives a budget window created this way its first window run, finding each year's simulations by key.


## [0.31.0] - 2026-12-01

### Added

- When the gateway submits an annual job, it now chooses the job's progress plan and stores it with the job: its kind of run's measured plan from the daily runtime estimates table, when that table has an estimate for the job's own country, region type and run type with a median for every stage, queue included, and otherwise its run type's default plan with the fixed percents. A running job's `progress` and `progress_max` come from that plan alone, so every gateway container gives the job the same answer. A job with a measured plan also reports `expected_duration_seconds`, `expected_duration_p90_seconds`, `stage_expected_seconds` and `estimate_sample_count`, and every running job with stage reporting reports `elapsed_seconds` and `stage_elapsed_seconds`, measured by the server when it answers. Other responses keep their shape.

### Changed

- The API v2 simulation app's US segment worker (the `SimulationSegmentWorkerUS` class and the plain `run_single_simulation_segment_us` function) requests 1 CPU and 12 GiB instead of 8 CPUs and 32 GiB, about a quarter of the list price per container-second. In production, segments kept about one core busy, and the containers that used the most memory reached 8.6 GiB (each container's 99th percentile).

### Fixed

- A queued US national job's `progress_max` now comes from its own run type, which the gateway decides at submission with the executor's rule and sends to the worker as `segmented`, instead of the highest limit of either run type, so its progress bar no longer climbs to 24% while queued and then drops to 4% once the worker starts it.
- Stage 12 now labels a UK constituency or local-authority report with the release's data version, as API v1's calculation does, instead of the revision of the local-area dataset both load. A UK-wide or nation report on the local-area dataset keeps that dataset's revision, as API v1's local-area breakdown run reports it, and US labels are unchanged.

### Removed

- Removed the plain `run_single_simulation_us`, `run_single_simulation_uk` and `run_single_simulation_segment_us` functions from the API v2 app. The workers exist only as methods of `SimulationWorkerUS`, `SimulationWorkerUK` and `SimulationSegmentWorkerUS`, and the entry service, the report coordinator and the segment fan-out start them only through those classes, with no fallback to a plain function. An API v2 app deployed before the classes, such as an older .py version's app made the default by hand, can no longer run standalone simulation runs or cliff calculations.


## [0.30.0] - 2026-11-30

### Added

- `POST /household-calculations` also takes a household given in the request instead of a stored one: `{country, household, policy?, year, axes?, add_missing_variables?, spm?}`, with the household situation and parameter values as API v1's `/{country}/calculate` takes them. Its job names no stored household, policy or dynamic, keeps the situation and parameter values in `household_situation` and `policy_parameter_values`, and stores nothing in `households` or `policies`; the household function receives the situation unchanged. A body with both `household_id` and `household`, or neither, is refused with 422. Reading such a job returns `household_id` as null. Each deployment from `main` deletes the jobs of households given in the request that finished more than ten minutes earlier and whose versions are not those of the household function the v2 default now runs.


## [0.29.0] - 2026-11-30

### Added

- A new scheduled Modal app, `policyengine-simulation-runtime-estimates`, runs once a day in each Modal environment. It reads the last 30 days of successful production `run_simulation` records from the central log view in BigQuery and stores, in the Modal Dict `simulation-api-runtime-estimates`, the median and 90th-percentile total and per-stage durations, with sample counts, for each country, region type and run type with at least 20 runs, and for each country and run type across region types. UK local-area breakdown runs are left out. The table's model, `RuntimeEstimateTable`, is in the contract library, so the gateway can read it. The app reads BigQuery as the `simulation-runtime-estimates` service account through Modal workload identity, from two new GitHub repository variables, `RUNTIME_ESTIMATES_GOOGLE_SERVICE_ACCOUNT_EMAIL` and `RUNTIME_ESTIMATES_GOOGLE_WORKLOAD_IDENTITY_PROVIDER`; its deploy fails without them, and a failed deploy of this app in the staging deployment skips the production deployment.
- Each call of the v2 app's simulation workers, `SimulationWorkerUS`, `SimulationWorkerUK` and `SimulationSegmentWorkerUS`, and of the plain functions kept for callers on older code, now carries `container_start` (`restored_from_snapshot`, `took_snapshot` or `no_snapshot`) and `container_call_number` on its operation log record and span, as the run_simulation app's workers already do, so one query shows both apps' restores. Each such call's operation also names the v2 app in `modal_app_name`.
- The v2 app's US workers, `SimulationSegmentWorkerUS` and `SimulationWorkerUS`, now run one warm-up calculation before Modal takes their memory snapshot, so a container restored from the snapshot starts with the year's parameter values built. The warm-up calculates the reform side of the first region group the v2 cache precomputes (Hawaii, Iowa and Wisconsin) for 2026, under a raised Child Tax Credit base amount, only in a container Modal takes a snapshot from. It reads no Modal Secret, opens no connection, sends no telemetry, doesn't count as a worker call and leaves nothing for later calls; a failure only logs a warning. Containers that take a snapshot start later by about one segment's calculation. The UK worker doesn't warm up yet.

### Changed

- The v2 app's simulation workers' log records, spans and metrics now carry the policyengine.py version that served the call as `service.version`, in place of the observability package's fallback `0.1.0`. Their `service.name` values are unchanged.

### Fixed

- Each `run_simulation` operation record now carries the reform stage's duration, as `job_stage_seconds_policy_change`. It was recorded as `job_stage_seconds_reform`, which the observability library drops because the key contains "reform", so no record had it. The other `job_stage_seconds_<stage>` attributes keep their names.


## [0.28.2] - 2026-11-30

### Fixed

- The v2 simulation workers and segments, which serve API v2's run path and the comparison path, no longer keep taking inputs in a container after an input is cancelled; on 2026-11-21 that left a US segment container failing its later inputs with `module 'policyengine_core.parameters' has no attribute 'ParameterNode'`. After an input ends in Modal's cancellation, or in another `BaseException` that is not an `Exception` apart from a preemption, the worker asks Modal to send that container no further inputs, so the next input starts in a new container.


## [0.28.1] - 2026-11-30

### Fixed

- Stage 12 simulation workers no longer fail after their calculation when two requests writing their output file to the bucket stop making progress, or when a request sends the file slowly. Every Stage 12 artifact write, for API v2 simulation runs and for comparison-path reports alike, now gives each HTTP request 120 seconds instead of the storage library's 60, and starts new requests for 420 seconds instead of 120. A write therefore survives three stalled requests instead of one, and the largest output file (17.9 MB) is sent in one request at 150 KB/s or faster.

  A write of up to 8 MiB whose requests all stall while sending its file can now take up to 540 seconds instead of 180. A larger file, sent as a resumable upload, can take twice that, and a request that stalls while connecting or waiting for its response can take longer. The Modal timeouts that hold two such writes after a full wait are longer: the US simulation worker's from 3,900 to 4,800 seconds, and the report coordinator's from 5,400 to 6,900 seconds. The coordinator's child-wait window follows the US worker's timeout, and the time it keeps to finish a report grows from 600 to 1,200 seconds. The UK simulation worker's 3,000 seconds already hold them.


## [0.28.0] - 2026-11-27

### Added

- Each annual job's `run_simulation` operation record now carries `job_queue_seconds`, the seconds from the gateway's submission of the job to its start in the worker. The gateway sends the submission time with the spawned job as the `_job_submitted_at` parameter; the worker leaves it out of its logged attributes and removes it before the calculation. Years that a budget-window batch spawns carry no queue time.

### Fixed

- Current-law US national baselines of comparison-path reports in the v2 report app (shadow comparisons with production jobs, and the operator-only `POST /internal/stage12/reports`) load their region-group segments from the precomputed baselines again, for the years and SPM selection the precompute stores. Since the precomputed baselines were planned as simulation runs store them, the comparison-path coordinator still gave its baseline the report's plan, so every segment computed a cache key the precompute never stores and calculated its baseline. It now gives the baseline the baseline's stored plan whenever that plan holds every column the report reads from it, as a report run's coordinator does; a report with `include_cliffs: true` and every reform keep the report's plan. A comparison report whose reform turns a labour-supply response on, and whose baseline's own policy turns none on, now splits its US national baseline into 20 region-group segments instead of calculating it in one container.


## [0.27.4] - 2026-11-27

### Changed

- The v2 app's US and UK simulation workers and its US segment worker are now methods of Modal classes, `SimulationWorkerUS`, `SimulationWorkerUK` and `SimulationSegmentWorkerUS`, whose containers restore from memory snapshots with their own country's models already loaded, and for the US the SPM capability too. The report coordinator, the US worker's segment fan-out and the simulation entrypoint start them through the classes; the entrypoint falls back to the plain functions on apps deployed before the classes, and the v2 app keeps those functions, without snapshots, for callers still running older code. Deploying the v2 app now refuses Modal clients older than 1.6.4, as deploying the run_simulation app already did.


## [0.27.3] - 2026-11-27

### Changed

- The v2 report app's cache now plans, builds and looks up its files through the same level handlers as the run_simulation app, with its own list of the levels it covers (US national and state year files, and the 20 state-group baselines). Its keys, store paths, files and fixed baseline IDs are unchanged. The files now sit under `prebuilt/us/<dataset>/<state or "all">/` in the US worker image, every manifest entry records its folder, so the manifest digest changes once, and the image build checks the years and file counts the deploying machine computes from the handler settings.


## [0.27.2] - 2026-11-27

### Changed

- The simulation service reads a stored dynamic's values from API v1's `dynamic_parameter_values` and their names from `dynamic_parameters`, where API v1 keeps dynamic parameters apart from policy parameters, and its readiness check requires `SELECT` on both tables. It no longer reads `parameter_values.dynamic_id`.


## [0.27.1] - 2026-11-27

### Changed

- The simulation workers' snapshot hook now runs one warm-up calculation of a region group baked into the image, for the first precompute year, in each container Modal takes a memory snapshot from. Containers restored from the snapshot then start with part of the work their first calculation for that year would otherwise do, which made their first calculation 11 to 16 s faster on Modal `testing`, on 8 CPUs and on 1 CPU. Containers that take a snapshot start about 70 to 100 s later. A warm-up that fails or can't run safely only logs a warning, and the container starts as before.


## [0.27.0] - 2026-11-26

### Removed

- Versioned simulation apps deployed from this release define their workers only as the `SimulationWorker` and `SimulationSegmentWorker` classes. The plain `run_simulation` and `run_simulation_segment` functions, which served callers still running the code from before the classes, are removed.

  The gateway now spawns comparison simulations only through the `SimulationWorker` class, and no longer falls back to the plain `run_simulation` function of apps deployed before the classes. A comparison request pinned to one of those apps (every policyengine.py release before 6.20.0) now fails instead of running there. Budget-window requests still run on those apps, which spawn their own yearly simulations.

  A rollback that would move `latest` to another app that defines no `SimulationWorker` class is now refused, and routing is left unchanged. Undoing the pending publication's own plan still puts back what it replaced, so it can put `latest` back on an app from before 6.20.0 if `latest` was on one before that deployment; every unpinned comparison request then fails.


## [0.26.3] - 2026-11-26

### Changed

- The run_simulation app's precomputed year files and current-law baselines are now planned, built and looked up through handlers that take a country and a dataset level (national, group of states, state, district, UK nation, UK local area). US results and the set of US files built are unchanged, but the files have new keys (`yf1` year files, `bl3` baselines, including the policyengine-core version), sit under `prebuilt/<country>/<dataset>/<subset>/` in the image, and are listed in one `mf2` manifest per country, whose recorded SHA-256 and size the image build checks for each file. The precompute takes `--country` (default `us`). The first release with this change recomputes every US file once, as a .py version update does.


## [0.26.2] - 2026-11-26

### Changed

- Segment children of segmented national runs (the `SimulationSegmentWorker` class and the plain `run_simulation_segment` function) now request 1 CPU and 10 GiB instead of 8 CPUs and 32 GiB. A child calculates one region group (a set of states) in one process, so it uses one CPU. With both countries' models loaded it uses about 3.4 GiB for a precomputed year (2025–2027), and about 6.9 GiB for another year, whose dataset and current-law baseline it builds itself. At list price, the 20 children of a segmented national run cost about a fifth as much.


## [0.26.1] - 2026-11-26

### Changed

- A simulation naming a stored dynamic with no parameter values, economy or household alike and their re-runs included, is refused with 400 `dynamic_without_values` instead of being calculated and stored as current law. API v1 stores no dynamic without values, so such a dynamic's values are stored where this release doesn't read them.


## [0.26.0] - 2026-11-26

### Added

- Each `run_simulation`, `run_simulation_segment` and `run_budget_window_batch` call's operation log record and span now carry `container_start` (`restored_from_snapshot`, `took_snapshot` or `no_snapshot`) and `container_call_number`, the call's number in its container. Cloud Logging and Cloud Trace can then tell calls in containers restored from a memory snapshot apart from others, and the spans of those containers' first calls show the setup time left after a restore.


## [0.25.0] - 2026-11-25

### Added

- Household calculations (`POST /household-calculations`) take a `dynamic_id`, and each side of a household report takes one, as economy simulations do: the dynamic's values are applied with the policy's, the job stores it in `household_jobs.dynamic_id` and the job's state returns it, each household simulation's key names it, and a stored household report whose side names a dynamic is re-run with it.

### Changed

- Every simulation, economy and household alike, refuses a dynamic stored for another country as `unknown_dynamic`, as it refuses another country's policy, and the refusal's detail names the country. To check, sim reads `dynamics.country_id`, which API v1's migration `9d1d12a7ac58` (PolicyEngine/policyengine-api#4325) added.


## [0.24.0] - 2026-11-25

### Removed

- The simulation service and the v2 Modal runtime no longer map `reports.label`, `description` and `user_id`, `report_runs.trigger` and its four cliff columns, or `budget_window_runs.trigger`, which API v1 drops. They work on a database with or without those columns.


## [0.23.1] - 2026-11-25

### Changed

- The simulation workers now run as Modal classes whose containers restore from memory snapshots with both countries' models and the SPM capability already loaded, so a fresh container skips that setup. The gateway still reaches the `run_simulation` function of apps deployed before this change, and each app keeps `run_simulation` and `run_simulation_segment` as plain functions for callers still running the earlier code while a deploy is under way.

  Deploying or running the executor's app with a Modal client older than 1.6.4 now fails with an error, because containers restored from a memory snapshot reload Secret values only from 1.6.4.


## [0.23.0] - 2026-11-24

### Added

- `POST /reports` and `POST /reports/{report_id}/runs` accept `include_cliffs: true` again: once the request has ended on its report run, created or joined, the Simulation Entrypoint finds or creates the cliff calculation (a row of API v1's `cliff_impacts`) of each simulation run that report run names, and starts the run's simulation function in its cliff mode only for a calculation it created, so identical requests share one calculation per run. The answer names each side's cliff calculation and its status in `cliffs`. `include_cliffs` is never stored, keyed or passed to the coordinator, and a report stored before keys asking for cliffs is re-run with its runs' cliffs instead of a 422. A budget window's or household report's re-run asking for cliffs is refused with 422 `cliffs_not_available`.

### Changed

- The simulation executor's Modal client is now 1.6.4 or newer (it was 1.4.2). 1.6.4 is the first Modal release whose containers reload Secret values when they restore from a memory snapshot. No executor function uses memory snapshots yet; this is the client they need.


## [0.22.0] - 2026-11-24

### Added

- A v2 simulation worker can now calculate a simulation run's own cliff result: a call whose context names a row of API v1's `cliff_impacts` calculates that run's simulation again with .py's cliff columns and records its weighted cliff gap and cliff share, once, on that row, and the stuck-run sweep fails one whose call ended. The worker's operation record names `cliff_impacts` and the row in telemetry. A report run's completion no longer writes `report_runs`' four cliff columns. Nothing starts a cliff calculation yet, and a report asking for cliffs is still refused.


## [0.21.0] - 2026-11-18

### Added

- Each v2 Modal function's telemetry operation now names the API v1 row its call works on and its own Modal call, so an operation that Modal interrupted leads straight to its row: `database_table` (`household_jobs`, `report_runs` for a report run or a household report run, or `simulation_runs`), `database_row_id` and `modal_call_id`. A US segment worker names the simulation run of the worker that started it. The IDs go to the operation's log records and span, not to metrics.

### Fixed

- The Stage 12 runtime's log records now carry their fields: the result comparison's three logs and a child simulation's failed state update or cancellation passed them only as standard-library `extra=` keys, which the observability runtime doesn't emit. They now go through `log_extra`. The Stage 12 runtime's logger is also set to INFO, so its INFO records, such as `stage12_result_comparison_completed`, are no longer discarded by the root logger's WARNING level.
- The Simulation Entrypoint's log records now carry their fields. 31 of its 34 log calls that pass fields passed them only as standard-library `extra=` keys, which the observability runtime doesn't emit, so their records in Cloud Logging named no job, report, run or error type. Every log call now passes its fields through `log_extra` in the shared observability library, and a call about an API v1 row names it with `database_table` (`household_jobs`, `reports`, `report_runs` or `simulations`) and `database_row_id`: a key such as `household_job_id` would be dropped by the runtime's key filter. A budget window's `started_years` are now joined into one string, since the runtime drops lists. The Entrypoint also sets its package logger to INFO, so its INFO records (a deferred budget-window year, a refused bearer token) reach the runtime: the root logger's WARNING level discarded them.


## [0.20.0] - 2026-11-18

### Added

- The rule `sim.persistence.orm-only` requires database code to declare tables as SQLAlchemy ORM mapped classes and to run every statement through an ORM Session. The unused `policyengine_fastapi.database` module is removed.

### Changed

- The Stage 12 deployment check now uses one database connection for its role check, schema reads and rolled-back test writes, so it needs one free client slot on the database pooler. The check now fails after 15 minutes if the database stops responding.
- Run the simulation service's economy reports, simulations, re-runs and budget windows on SQLAlchemy ORM sessions and mapped classes.
- Run the simulation service's household job and household report stores on SQLAlchemy ORM sessions and mapped classes.
- Require SQLAlchemy ORM sessions and mapped classes in all of sim's database code, run the database privilege check on them, and remove the unused SQLModel dependency.
- Described the database tables as SQLAlchemy ORM mapped classes and added ORM sessions with a per-transaction statement timeout. The schema and the service's behaviour don't change.
- The v2 Modal runtime's database stores now run on SQLAlchemy ORM sessions. They send the same statements as before, plus one `SELECT true` that checks out each operation's connection. Only that opening step is retried, so a write is never repeated. The Stage 12 deployment check now repeats a step when the database refuses or loses a connection.

### Fixed

- `POST /household-calculations` answers 500 `internal_error`, not 503 `database_unavailable`, when the database fails after the household job's row was inserted, since PostgreSQL may have applied the commit and the job may exist. It logs the failure as `household_job_outcome_unknown` with the commit error's type, and still answers 503 `database_unavailable` when no job was written.


## [0.19.1] - 2026-11-17

### Changed

- The simulation service and the v2 Modal runtime use one library of the Public API's table models, `policyengine-simulation-persistence`. The Stage 12 library's stores, which the v2 coordinators, workers, household functions and stuck-run sweep use, now import its models of `report_runs`, `simulation_runs`, `budget_window_runs` and `household_jobs`, and its new complete models of the twelve result tables, instead of partial models of their own, and connect with its engine and URL check. They write the same columns as before. The v2 Modal images copy the library. CI's comparison with the Public API's tables now covers the result tables, a new test checks the Modal worker role's grants and writes against the Public API's, and the Stage 12 library's database tests, which skipped in CI, run in the `Public API schema` job as that role. A malformed Modal worker database URL now raises the service's "Simulation database URL" error.


## [0.19.0] - 2026-11-17

### Added

- `POST /reports` takes `data_source: "local_area_dataset"` on UK-wide and nation economy reports: the report runs on the bundle's local-area dataset (the one constituency and local-authority regions use) and returns its full results with its constituency and local-authority results. Another value, another country or region, and a release that routes those areas to no dataset of their own (`no_local_area_dataset`) are refused with 422. The staging economy check's Wales report runs on that dataset.

### Removed

- `POST /reports` (economy reports and budget windows) and `POST /simulations` no longer take `dataset_name`, and refuse it with 422: a report or simulation runs on the dataset the catalog gives its region, or on the local-area dataset with `data_source`. The Public API stopped sending it in PolicyEngine/policyengine-api#4307, which must be deployed first.


## [0.18.0] - 2026-11-17

### Changed

- Identical simulation, report and budget-window requests now end on the same rows, sent together or apart. `POST /reports` (economy, budget-window and household reports), `POST /simulations` and the re-run routes find or create each simulation and report by a key of its definition and join its run on the default worker's versions when one hasn't failed and wasn't forced, so the service starts a Modal calculation only for a run its own request created; a budget-window year and a single-year report of that year share their simulation runs. A re-run with `force`, and every re-run of a report created before keys, calculates an extra run marked forced that nothing joins. No re-run answers 409 `run_in_progress` any more. The service stores no report label, description or user and no run trigger on these shared rows: `label` and `description` are accepted, optional, and not stored.

### Removed

- `POST /reports` refuses `include_cliffs: true` with 422 `cliffs_not_available`, and so does a re-run of a stored report that asked for cliffs, until cliff impacts are calculated for each simulation run.
- The Simulation Entrypoint's deployment no longer sets `V2_SIMULATION_OUTPUT_BUCKET` on its Cloud Run service or requires the `beta` and `prod` GitHub variable of that name for the entrypoint's deploy step; the service never used it. The Stage 12 deployment steps still pass it to the Modal coordinator and workers, which write simulation output files to that bucket. The simulation persistence library drops the create functions that use no definition keys, the search for an earlier succeeded simulation run to reuse, and the `reuse` parameters of the economy store's input reads, none of which the service has called since reports, simulations and runs are found or created by key. Requests and answers are unchanged.


## [0.17.1] - 2026-11-17

### Changed

- Stage 12 report runs, economy and household, can share simulation runs. A report run's coordinator now starts a worker for any simulation run that is pending with no Modal call, whichever report run created it, and waits for a run another call holds instead of cancelling or releasing that call; once that call ends, it reads the run's stored file, fails with the run's own recorded failure, or fails the run if the call ended without recording an outcome. The household function first calculates the sides it can claim, then waits the same way, reading the run before each probe, for up to 780 seconds from its start. A failing, cancelled or pre-empted coordinator or household function no longer fails simulation runs it doesn't hold, which other report runs may share. A report run may name one simulation run on both sides, and that run is calculated once. Each simulation run now stores an output that depends on its simulation alone: the labour-supply response columns only when its own policy turns a response on (a report reads them as zeros otherwise), in the US the two inputs the labour-supply output reads, and never the cliff columns. So a report run asking for cliffs fails with `cliff_impacts_unavailable` until cliffs return as a calculation of each simulation run. The precomputed US baselines are planned the same way, so the first deployment computes them again under new cache identities, and a comparison-path call's US national baseline (a shadow comparison with a production job, or the operator-only `POST /internal/stage12/reports`) no longer reads them. The stuck-run sweep's 24-hour age limit now fails a simulation run that records a Modal call whatever report runs name it; a run no call has claimed still waits for the report runs naming it.


## [0.17.0] - 2026-11-17

### Removed

- Staging deployments no longer calculate a staging household or create a staging economy report through the v2 routes after moving the v2 default. Those checks need the Public API's catalog to have the release's policyengine.py version, which it publishes only once the Public API itself moves to that version, after this service has deployed it.


## [0.16.1] - 2026-11-16

### Changed

- US simulations for 2036 now run: the worker uses policyengine.py 6.20.0, with policyengine-us 2.2.2 and spm-calculator 1.1.0, whose SPM forecast covers 2022–2036. 2037 is now the first year the worker refuses with `SPM_YEAR_UNAVAILABLE`. Stage 12 results for US national runs keep reporting the release's data version, as the main path does, now that the bundle addresses the national dataset by a Hugging Face commit.
- Updated policyengine.py from 6.17.1 to 6.20.0 in the simulation runtime.


## [0.16.0] - 2026-11-16

### Added

- Stage 12 now calculates UK-wide and nation reports on the release's local-area dataset (the dataset UK constituency and local-authority regions use): the UK worker loads that dataset, and such a report's run returns its full results together with its constituency and local-authority results and the codes of the areas disclosure control withheld, which it stores as `withheld_area_codes` rows; such a run fails if a level has no estimated area, published or withheld. The economy output gains optional `constituency_withheld_codes` and `local_authority_withheld_codes`, left out of every other result. The v2 version manifest's UK entry declares the local-area dataset (`local_area_reports`), under a new key that readers released before it never read.


## [0.15.0] - 2026-11-13

### Added

- `POST /reports/{report_id}/runs` also re-runs a stored budget-window report, as a new budget-window run with a report run per year on each year's own simulations, its first years started as a new window's are.
- `POST /reports/{report_id}/runs` also re-runs a stored household report, in the report's own year, as a new report run with a new run of each side's own household simulation, started by one household function call; household runs are never reused, so `force` changes nothing.
- The Simulation Entrypoint re-runs a stored economy report or simulation on the current .py version through `POST /reports/{report_id}/runs` and `POST /simulations/{simulation_id}/runs`, as a new run started by run ID, keeping every earlier run. A report's re-run reuses a run of each side's own simulation that succeeded on the same versions unless `force` is set; a record with a run pending or running is refused with 409 `run_in_progress`.


## [0.14.0] - 2026-11-13

### Added

- The Simulation Entrypoint creates household reports through `POST /reports` with `report_type` `household`: one stored household, for its default year, under a baseline and an optional reform, each a new household simulation run. One household function call calculates the report run, writes each simulation run's `household_result` and finishes the report run.


## [0.13.0] - 2026-11-12

### Added

- Calculated budget windows on the detailed-save path. `POST /reports` takes
  `report_type` `budget_window` with `budget_window_size` (1 to 75 years,
  ending by 2200) and creates a report run per year, answering 201 with the
  report, the first year's run, the window run and every year's runs. At
  most five years run at once: the service starts the first ones, and when a
  year ends its coordinator starts the window's next waiting years. The
  window is marked succeeded when every year has succeeded, or failed as
  soon as a year fails. The stuck-run sweep leaves a window's waiting years
  to the window, fails a window when it fails one of its years, and settles
  a window that no year advances any more.

### Changed

- Raised the v2 functions' Modal container limits so budget windows at their
  cap don't wait behind them: the coordinator to 25, each simulation worker
  to 50, and the US segment function to 1,000.


## [0.12.0] - 2026-11-12

### Added

- The Simulation Entrypoint creates economy reports and simulations through `POST /reports` and `POST /simulations`, in the Public API's run tables, and starts their calculation on the v2 coordinator and workers by run ID; a report reuses a matching simulation run that already succeeded. `GET /reports/{report_id}` and `GET /simulations/{simulation_id}` return each record's newest run, and every staging deploy checks a small economy report.


## [0.11.1] - 2026-11-12

### Changed

- The v2 Modal coordinator and workers now coordinate a detailed-save report run on the Public API's run tables alone, and create or claim no Stage 12 evaluation record. `coordinate_report` takes the report run named in its context, with no evaluation record: it claims that run under its Modal call ID, checks that the report input names it and its two simulation runs, and starts a worker for each simulation run it doesn't reuse, whose context names that simulation run (the new `simulation_run_id` field). Each worker claims its own simulation run under its own Modal call ID, as the household functions claim their jobs, and records its output file or failure only while it holds the run. A simulation run can also be calculated on its own, by starting `run_single_simulation_us` or `run_single_simulation_uk` with a simulation that has no output plan. A pre-empted coordinator's restart releases each simulation run its earlier worker holds and starts it again, and a failed or cancelled coordinator fails its report run and the simulation runs it left unfinished. Comparison-path calls, which pass an evaluation record, work as before.


## [0.11.0] - 2026-11-11

### Added

- The v2 Modal coordinator now uses the stored output file of a report run's baseline or reform simulation run that already succeeded, instead of calculating that simulation again. It reads the file once, from whichever Cloud Storage bucket the run's `output_uri` names, and checks its SHA-256 digest, its year and versions against the report's simulation, its dataset and region against the report run's other simulation run, its planned outputs, and its SPM calculation receipt against the SPM selection a worker would resolve. A run or file it can't use fails the report run, before any worker starts, with a `reused_simulation_output_missing`, `reused_simulation_output_unreadable`, `reused_simulation_output_digest_mismatch`, `reused_simulation_output_incompatible`, `reused_simulation_spm_mismatch` or `reused_simulation_run_mismatch` error, and the coordinator never writes to a reused simulation run.

### Changed

- A Stage 12 call that records a report run in the Public API's `report_runs` and `simulation_runs` now writes each simulation output file to the environment's simulation output bucket, named by the new `V2_SIMULATION_OUTPUT_BUCKET` variable (`policyengine-v2-staging-simulation-outputs` or `policyengine-v2-production-simulation-outputs`), under `simulation-runs/<environment>/<country>/<simulation run ID>/output-<SHA-256>.parquet`, and records that URI as the simulation run's `output_uri`. That bucket deletes nothing, so a later report run can reuse the file; the Stage 12 artifact bucket, where these files went before, deletes objects after 30 days. Such a call fails before it claims anything when the variable is unset. Comparison runs, and a report run's inputs and aggregate, stay in the artifact bucket. The deployment copies the variable into the `stage12-evaluation-runtime` Modal secret, and its Stage 12 checks require the variable and write a canary object to the bucket.


## [0.10.1] - 2026-11-11

### Fixed

- A GET request, such as a job or budget-window status read, that Modal answers with its own `modal-http: internal error` 500 because the gateway's container stopped mid-request (as when Modal preempts it) is now sent again by the Simulation Entrypoint: up to twice, after waits of 0.5 and 1 second, with no attempt starting more than 5 seconds after the read began, and the whole read ending within the entrypoint's 25-second gateway read timeout. The first answer from the gateway itself is relayed, so the request is no longer recorded as an error, and each read sent again is recorded as a WARNING event, `simulation_entry_backend_read_retried`, with its job or batch ID and attempt counts. Only when Modal answers every attempt does the caller get a 503 with `Retry-After` instead of that 500, so pollers keep waiting instead of reporting a failed job. A failed job's 500 from the gateway, and a submission's 500, are relayed unchanged and never sent again.


## [0.10.0] - 2026-11-11

### Added

- Added `POST /household-calculations` and `GET /household-calculations/{household_job_id}` to the Simulation Entrypoint. A submission names a household, and optionally a policy, stored in the Public API, with optional axes and SPM settings; the service reads them, creates a `household_jobs` row for the household's default year on the v2 version manifest's default worker, and starts its household function's call, answering 202 with the job's `job_id` and status, or 400, 422, 500 or 503 with the reason. A 202 `pending` may also be a job whose call Modal didn't confirm and whose state couldn't then be read: poll it rather than submitting again. A read returns the job's status, result document and error message. A stored policy value with no end date applies to the end of 2200. Every deploy now gives the entrypoint the Modal token and the v2 manifest's Modal environment, and every staging deploy calculates the household that the `beta` variable `SIMULATION_STAGING_HOUSEHOLD_ID` names.


## [0.9.0] - 2026-11-10

### Added

- Added `calculate_household_us` and `calculate_household_uk` to the v2 Modal application. Each call calculates one household, with optional axes, for one year under one policy, the way the Public API calculates households, in an image without datasets; a baseline and its reform are two calls. Given a household job's ID, a function claims that job under its Modal call ID and records its result, or its failure document with a one-line summary, as the Modal worker role, whose database secret is the functions' only secret; a call that names no job touches no database. The stuck-run sweep also fails household jobs nothing will finish. Version manifest schema version 2 records each country's capabilities, and the Simulation Entrypoint's comparison runs accept only economy-capable countries. Nothing calls the household functions yet. The pre-merge Modal image check now builds every v2 image.


## [0.8.4] - 2026-11-10

### Changed

- The Simulation Entrypoint answers `POST /ping` itself instead of forwarding it to the old gateway. The answer is unchanged: the request's `value` plus one, as `incremented`. While the old gateway is unavailable or times out, `/ping` now answers 200 instead of 503 or 504. Its responses no longer carry `X-PolicyEngine-Simulation-Backend: old_gateway`, and it no longer records the `simulation_entry_backend_response`, `simulation_entry_backend_timeout` or `simulation_entry_backend_unavailable` telemetry events.


## [0.8.3] - 2026-11-10

### Changed

- Updated policyengine.py from 6.16.0 to 6.17.1 in the simulation runtime.


## [0.8.2] - 2026-11-10

### Fixed

- An error raised while Stage 12 recalculates an incomplete cache file, including a Modal preemption, is no longer chained to the output-plan check that found the file incomplete, so the telemetry error report groups it by where it was raised.


## [0.8.1] - 2026-11-10

### Fixed

- A Modal preemption of a simulation worker, segment worker or Stage 12 function is now recorded as an interrupted operation at WARNING instead of a failed one at ERROR, so the preempted call no longer opens telemetry error issues. Modal delivers a preemption to these synchronous functions as `KeyboardInterrupt` and runs the same input again; the observability library, the executor, the gateway and the entrypoint now require policyengine-observability 3.0.7, which records an operation or request that ends in `KeyboardInterrupt` with the outcome `interrupted` at WARNING and leaves it out of `policyengine.error.count`. The request and operation count and duration metrics get `interrupted` as a new value of their `outcome` attribute. An operation's span, or a span opened with `runtime.span`, that ends in `KeyboardInterrupt` is no longer set to error: its status stays unset and it gets the attribute `policyengine.outcome` set to `interrupted`. This applies to the executor app this release deploys; executor apps deployed for older policyengine.py versions keep the earlier behaviour until they are redeployed.

  A child call that a preempted Stage 12 segment runner or report coordinator cancels still writes an ERROR record, and so does each running segment of a segmented US simulation cancelled that way: Modal ends a cancelled call with `InputCancellation`, which is not a `KeyboardInterrupt`.

  The move from 3.0.4 also brings 3.0.5's change: a record written while a FastAPI endpoint runs, such as `exception.recorded`, carries the matched route template as `http.route` instead of `<unmatched>`.


## [0.8.0] - 2026-11-10

### Added

- A scheduled Modal function, in the new Modal application `policyengine-simulation-run-sweep`, marks the Public API's report runs and simulation runs failed when nothing will finish them: a pending or running run whose recorded Modal call has ended, or a pending run that still has no Modal call recorded ten minutes after its creation. It checks every ten minutes and is safe to run twice at once. It leaves a run alone while Modal reports its call running, or can't report it, until the run is 24 hours old, counted from its first claim or, if it was never claimed, from its creation, longer than any of its calls can run; then it fails the run whatever Modal reports. Each deployment from `main`, a main deployment or a Stage 12-only one, deploys it after every check passes, with the Stage 12 v2 default, and puts the default back if its deploy fails. It needs the Modal secret `policyengine-modal-worker-database`, which the v2 workers' deployment already requires.


## [0.7.0] - 2026-11-09

### Added

- The v2 Modal report coordinator and its US and UK simulation workers can record a report's run in the Public API's run tables: when a call names a report run and its baseline and reform simulation runs, they write those runs' status, output file and economy results with the Modal worker role's credentials, from the Modal secret `policyengine-modal-worker-database`. The report run is marked succeeded in the same transaction as its result rows. On pre-emption the coordinator of such a call cancels its child calls and resumes when Modal restarts it. Comparison runs behave as before.


## [0.6.2] - 2026-11-09

### Fixed

- A deployment no longer treats a Stage 12 v2 manifest that Modal expired as an empty one. A scheduled workflow reads every key of the manifest once a day in `staging` and `main`, so Modal's expiry of a Dict entry after 7 days without a read or write no longer removes it, and fails when it is missing. A deployment's worker publication now refuses a missing manifest before its checks, instead of making its unchecked worker the default and leaving out every earlier worker; an operator starts a new or lost manifest with `update_v2_version_manifest --first-publication`, which refuses a manifest that exists.


## [0.6.1] - 2026-11-09

### Changed

- A deployment that publishes Stage 12 now adds its v2 worker before its checks without moving the v2 manifest's default version, and moves the default to the new worker only after every check and the Cloud Run promotion pass, writing back the manifest it replaced if a later step fails or the run is cancelled. So Stage 12 reports reach a new release's worker only after that environment's checks pass, except the first worker in an empty manifest and a redeploy of the same version, whose worker is replaced in place.


## [0.6.0] - 2026-11-09

### Added

- CI checks sim's models of the tables the simulation service writes against the tables the Public API's migration chain builds at a pinned Public API commit, and that the service's role can write them; a weekly run compares them with the Public API's default branch, and opens an issue, or comments on the open one, when that comparison fails.
- The Simulation Entrypoint connects to the Public API's database with its own role, mounted as `SIMULATION_SERVICE_DATABASE_URL` on every deploy, and models the tables it writes there (simulations, reports, their runs, budget window calculations and household jobs), with their foreign keys to the Public API's own tables. `GET /ready` reports whether it reached the database and whether its role holds every privilege it needs, the service logs any it lacks, a check that reached the database is reused for 30 seconds, and the candidate check requires them all. Every runtime secret is now resolved in its own assignment, so one that cannot be resolved stops the deploy.


## [0.5.5] - 2026-11-09

### Changed

- A deployment now publishes its release's routes before its checks without moving `latest`, and moves `latest` to the release only after every check and the Cloud Run promotion pass, then checks that unpinned requests reach it and puts `latest` back if that check fails. Unpinned requests in staging and production move to a new policyengine.py version only after that environment's checks pass, and rerunning only a deployment's failed jobs now completes it without republishing its routes.

### Fixed

- Retried a simulation's run-time dataset download up to twice (three attempts in all), with a jittered wait that doubles, when Hugging Face's connection failed, timed out, ended the response early or answered with a 5xx status, so one CDN timeout no longer fails a run. Rejected credentials (401, 403), a missing dataset (404), other 4xx responses and a SHA-256 mismatch are never retried.


## [0.5.4] - 2026-11-06

### Changed

- Updated policyengine.py from 6.12.1 to 6.16.0 in the simulation runtime.


## [0.5.3] - 2026-11-06

### Fixed

- The release sentinel check keeps polling a job through HTTP 502 and 504, as it already did for 503, until its 30-minute deadline. A gateway container restart while the check is polling, which the entrypoint reports as 504 (or passes on from the gateway's proxy as 502), no longer fails a release. If the deadline passes, the check names the last status it got, and it never waits past the deadline whatever `Retry-After` asks.


## [0.5.2] - 2026-11-05

### Changed

- Updated policyengine.py from 6.12.0 to 6.12.1 in the simulation runtime.


## [0.5.1] - 2026-11-05

### Changed

- Rule `sim.microdata.weight-stripping-confined` is now enforced: a read of raw values from a weighted frame or column that the executor's tests find anywhere but the body of `_count_output_entities`, the function that counts entities, fails them, with no recorded exceptions. Its empty baseline, `rules/baselines/sim-microdata-weight-stripping.txt`, is deleted.


## [0.5.0] - 2026-11-05

### Changed

- The manual rollback workflow's steps now run tested scripts under `.github/scripts/` instead of inline shell, with unchanged inputs, outputs and exit statuses. Rule `sim.ci.multiline-run-is-script` is now enforced with no baseline: any multi-line `run:` block in a workflow fails the quality-guards job.

### Removed

- US national, region-group and segmented national runs, and Stage 12 aggregation of a national report, no longer compute congressional district impacts: their `congressional_district_impact` is null, and the job-status response leaves it out. US state runs still list their own districts, from which nationwide reports now take each district; apps deployed for older policyengine.py versions are not rebuilt and still compute districts for national runs.


## [0.4.3] - 2026-11-05

### Changed

- Ran the `Changelog fragment` check from its own workflow on every pull request, whatever branch it targets and including each one in a stack, so the required check is never skipped; changing a pull request's base branch runs it again.


## [0.4.2] - 2026-11-04

### Changed

- The deployment workflow's routing publication steps and release-sentinel checks now run tested scripts under `.github/scripts/` instead of inline shell. Their inputs, outputs and exit statuses are unchanged.


## [0.4.1] - 2026-11-03

### Changed

- Withdrew the unreleased refusal of simulation years the model cannot project its dataset to (#970), until the Public API and the app refuse those years first.


## [0.4.0] - 2026-11-03

### Added

- A `breakdown=local_areas` run now fills `constituency_withheld_codes` and `local_authority_withheld_codes` on its `LocalAreaBreakdownOutput`, fields the contract and the gateway already accept. Each holds, sorted, the ONS codes of that level's areas that the run estimated (the areas with household weight) but disclosure control did not publish. That includes every estimated area when withholding cannot resolve the disclosure findings, and the list is `[]` when none were withheld. An area the run never estimated, such as one with no households in the dataset, is in neither list.

  Executors deployed for older policyengine.py versions keep leaving both fields out. The beta local-area breakdown check now requires both lists, sorted and without a published area.


## [0.3.0] - 2026-11-03

### Added

- UK local-area breakdown results (`LocalAreaBreakdownOutput`, the result of a `breakdown=local_areas` run) can now carry two optional fields, `constituency_withheld_codes` and `local_authority_withheld_codes`, and the contract and the gateway accept a result with or without them. Each will hold, sorted, the ONS codes of that level's areas that the run estimated but disclosure control did not publish: `[]` when none were withheld, and never an area the run did not estimate. No executor fills them yet.

  A result without them still validates, and its JSON leaves both keys out rather than writing `null`. This uses field-level `exclude_if`, so the contract now requires pydantic 2.12 or later. The gateway's OpenAPI document lists both fields as optional.


## [0.2.8] - 2026-11-03

### Changed

- Started no Stage 12 shadow comparison for a US state request (a `state/*` region in any case, or a bare two-letter code, which the runtime reads as a state), since the app will run every state for a nationwide report's congressional district view and Stage 12 is being replaced; the entry logs `stage12_comparison_run_skipped` with the new reason `excluded_us_state_region`, only for state requests the adapter would otherwise have compared. US national, congressional district and place requests and UK requests are compared as before, and the operator direct-submission route still accepts state regions.


## [0.2.7] - 2026-11-03

### Changed

- UK constituency and local-authority records no longer have `x` or `y` fields in the contract or in the gateway's OpenAPI document. A record that carries either, even as `null`, is now refused. The contract's pydantic requirement returns to 2.0 or later, since nothing uses field-level `exclude_if` any more.


## [0.2.6] - 2026-11-02

### Changed

- The executor no longer sends `x` or `y` on UK constituency and local-authority records. It no longer reads the `x` and `y` columns of policyengine.py's constituency lookup or attaches its packaged local-authority positions, and it no longer refuses a published area without a map position. Results it returns from now on carry neither key, which the contract already allows (#984). The beta integration check of a local-area breakdown now requires records without them.

  The executor no longer ships `coordinates_lad22.csv` and `coordinates_lad23.csv`. Each boundary version's local-authority codes now come from `codes_lad22.csv` and `codes_lad23.csv`, which list exactly the codes the coordinate files did, so detecting LAD22 or LAD23 codes, and its checks, are unchanged. The Stage 12 static runtime file smoke test reports `lad22_codes` and `lad23_codes` instead of `lad22_coordinates` and `lad23_coordinates`.


## [0.2.5] - 2026-11-02

### Changed

- Updated policyengine.py from 6.11.1 to 6.12.0 in the simulation runtime.


## [0.2.4] - 2026-11-02

### Changed

- The `x` and `y` fields of UK constituency and local-authority records, each area's integer position on the hex map, are now optional in the contract, as the first of three steps that remove them. A record validates with or without them, and one without them leaves both keys out of its JSON instead of writing `null`. The executor still sends both. The gateway's OpenAPI document no longer lists them as required, and the contract now requires pydantic 2.12 or later, the first release with field-level `exclude_if`.


## [0.2.3] - 2026-10-30

### Changed

- Promoted each staging deployment's tested Simulation Entrypoint revision to the staging service's stable traffic, as production deployments already do, in both the main deployment's beta job and the Stage 12 comparison path's staging deployment. The staging stable URL now serves the build that passed the staging tests; promotion runs the same stable-URL checks as production's and restores the previous revision when they fail, and the existing clean-up then deletes the staging service's older revisions except the promoted one and the one it replaced. Only a run from main promotes: a manual staging run from another branch tests its candidate but leaves the staging service's Cloud Run traffic and older revisions unchanged. The new rule sim.deploy.staging-promotes-tested-revision requires it.


## [0.2.2] - 2026-10-29

### Changed

- The beta deployment now runs its complete integration suite on seven pytest-xdist workers, so the six calculation tests run at the same time instead of one after another. The step should take about as long as its slowest test, about 5 minutes, instead of about 17.


## [0.2.1] - 2026-10-29

### Changed

- The gateway no longer records an exception, which `policyengine-observability` writes at ERROR severity, for a request it answers with a 400 or 404 client error: a `ValueError` from route resolution on `POST /simulate/economy/comparison` or `POST /simulate/economy/budget-window`, such as the unknown country sent by the authentication test that each deployment runs, an unknown job ID on `GET /jobs/{job_id}`, an unknown batch ID on `GET /budget-window-jobs/{batch_job_id}`, or an unknown kind on `GET /versions/{kind}`. Status codes and response bodies are unchanged, and each request's `request.completed` record still reports the response with outcome `client_error`. Server errors, and the 404 for a job whose gateway metadata exists but whose Modal call is missing or whose output has expired, still record their exceptions.

  On both economy submission routes, a `ValueError` or `HuggingFaceDatasetReferenceError` without an SPM error code, raised while describing the route's bundle or resolving its SPM settings, now returns 500 instead of 400. Only bad data in the deployed bundle manifest can raise it. The gateway logs the exception with its traceback and records it as a handled server error, and the response has `status: "failed"` and the redacted error `Simulation failed (correlation_id=...)` instead of the exception text. A coded SPM error still returns 400 with structured `errors`. Both routes declare the 500 in the gateway's OpenAPI document and in the entrypoint's, so the generated client's two submission functions handle it as a declared status.


## [0.2.0] - 2026-10-29

### Added

- Added changelog fragments: every pull request adds one or more files `changelog.d/<name>.<type>.md`, whose type (breaking, added, changed, fixed or removed) sets the version bump, and the `Changelog fragment` check, which CI complete needs, rejects a pull request that adds none, a file in a folder inside `changelog.d/`, an unknown type or an empty file. Added `CHANGELOG.md`, which starts with a 0.1.0 section holding the 63 entries of the former `changelog_entry.yaml`, and `VERSION`, the repository's release version, starting at 0.1.0.

### Changed

- A merge to `main` no longer deploys by itself. The new `versioning` job in `simulation-deploy.yml` raises `VERSION` from the merge's fragments, builds their `CHANGELOG.md` section with Towncrier, and pushes one release commit, `Update PolicyEngine simulation API`, with the GitHub App token; that commit's run deploys beta and prod and then publishes the API clients. A manual dispatch still deploys without a release. The daily dependency update and the policyengine.py update add their own fragments.


## [0.1.0] - 2026-10-28

Main as it stood when changelog fragments started. These entries were
collected in `changelog_entry.yaml`, one or more per pull request, and moved
here word for word. Each change deployed when its pull request merged, so
this date is the day the entries moved here, not the day any of them
deployed.

### Added

- Recorded in the routing state when each policyengine.py route was first published (published_at, by version) and when latest.policyengine last changed (latest_since, set by a publish that advances it, a forced latest or a rollback), and returned both from the gateway's /versions; a date is recorded only when the publish is that event, so states written before this change show no date for what they already route instead of a later, wrong one, and both fields are optional, so earlier states still read and validate; only ISO 8601 times with a timezone are kept (normalized to UTC in the state), and /versions types them as timezone-aware datetimes
- Added is_tax to each detailed_budget program (optional, null in outputs built before it), copied from policyengine.py's program statistics, so consumers sign a program's change as tax revenue or benefit spending without a list of their own; a UK benefit that has no row in the app's list, such as Scottish Child Payment, was otherwise drawn as a tax
- Added the rule sim.dependencies.uv-version-pinned, checked by a new uv-version quality guard with proof fixtures taken from the unpinned setup-uv step and the ghcr.io/astral-sh/uv:latest copy on main; every astral-sh/setup-uv step, uv container image reference, Modal uv_sync or uv_pip_install call, uv install script or release download, pip, pipx or uv tool install of uv, and uv self update must pin the one uv release written in the new .uv-version file, 0.13.6
- Added the rule sim.quality.python-file-length, checked by a new file-length quality guard with proof fixtures that its test writes to a temporary directory: a tracked Python file has at most 800 lines, or at most 1,500 if it is test code (a file under a tests or fixtures directory, or a conftest.py); the 14 files over their limit on main are listed in a baseline that may only shrink, so the rule starts ratcheted, with a downgrade section, authorized by the maintainer, whose tracking issue closes when the rule is enforced
- Added breakdown "local_areas" to the simulation request for UK requests whose region is absent, uk or one of country/england, country/scotland, country/wales and country/northern_ireland, refused with 422 for other regions (including country/ni), other countries, include_cliffs=true, segmented=true or a region_group (include_cliffs=false stays accepted); the job runs one baseline and reform on the local-area dataset alone, with the region's filter, and returns a LocalAreaBreakdownOutput (kind local_areas, model_version, policyengine_version, dataset, data_version, and constituency_impact and local_authority_impact as lists of their own record types), which the job status result now accepts alongside SingleYearMacroOutput
- Declared local_area_breakdown version 1 in the routing bundle manifest of apps whose policyengine.py bundle routes both UK area region types to one local-area release dataset (regional_release_kind local_area; an area_coded_national bundle, or one routing the two types to different datasets, does not count as routed), and made the gateway refuse breakdown with 400, before spawning, for any route whose manifest does not declare it, including legacy routes and routes pinned to an older version, since older apps ignore the field and would return a national result
- Made a routed local-area dataset fail as it loads, before any simulation, when it lacks any of the four household columns the area outputs read (constituency_code_oa, la_code_oa, region_code_oa and source_household_id), for breakdown, constituency and local-authority runs alike, in the runtime and in the Stage 12 worker; Stage 12 copies the same columns
- Kept breakdown requests out of the Stage 12 shadow comparison, which skips them as unsupported_options, and added beta integration checks of a UK local-area breakdown and of a UK national result without area data
- Added four registered dependency rules, checked by the locked-installs quality guard with proof fixtures; every project commits a uv.lock that PR CI checks with uv lock --check, every install in workflows, scripts, Makefiles, Dockerfiles, Compose files and Modal images installs the locked versions, every test command runs through uv run --frozen, and the daily update-dependencies workflow relocks every project; every uv sync and uv run now passes --frozen, and the five sites that cannot install from a lock are registered exceptions
- Added optional disclosure fields to UK constituency and local-authority records (disclosure_tier, reported or approximate, and the 90% interval bounds of the average and relative income change); records stored before this change still validate
- Added the rule sim.boundaries.sqlalchemy-and-alembic-only, with proof from the psycopg adapter of 08ebe1ca; code connects to databases only through SQLAlchemy, never by importing a database driver, and runtime code never changes the schema, which changes only through Alembic migrations; a guard parses every file under projects/*/src, libs/*/src and .github/scripts and rejects driver imports, alembic imports outside a migrations directory, create_all and drop_all, create and drop on tables, SQLAlchemy DDL statements and DDL text in string literals, which extends the Stage 12 DDL check's pattern to the gateway and every library
- Made the budget's reform-minus-baseline totals log a warning when the baseline and reform household frames carry different weights, since the change is then weighted by the reform's weights alone
- Added weighted-microdata rules to the registry, with proof from the #767 household count; the executor's code never aggregates a weight column as a value, reads raw values from weighted frames only in simulation_output_common.py, where any other read needs a recorded exception in a list that may only shrink and is now empty, and its output-builder tests build entity frames through one shared factory with non-uniform weights, while a doc-only rule records that weights, values, labels and counts each allow different operations
- Made CLAUDE.md and the Copilot instructions thin pointers to AGENTS.md, required workflow logic longer than one line to live in tested and shellchecked scripts, and registered the tracking-issue rule
- Added a rules registry (rules/registry.toml) with a standard-library tool that validates it, checks every rule is enforced where it claims, and renders docs/generated/rules.md and the Rules block in AGENTS.md
- Ran Stage 12 US national simulations as 20 region-group calls each, and built an independent, immutable Stage 12 cache of three annual US datasets and 60 current-law baselines before each deployment, publishing it only after a recorded determinism check and recording its release in the v2 version manifest under a new key, while the existing key keeps a copy that earlier readers accept
- Made the budget refuse a household count outside its country's plausible range (above 200 million in the US or 60 million in the UK, negative or not finite), raising ImplausibleEntityCountError instead of publishing a count like #767's

### Changed

- Pinned uv 0.13.6, the release in .uv-version and the one the current uv.lock files were written with, in all 23 astral-sh/setup-uv steps of the PR, image smoke, deployment, rollback, client publishing, package update and dependency update workflows, in the entrypoint and executor Dockerfiles (ghcr.io/astral-sh/uv:0.13.6 instead of :latest), and in the uv_sync calls of the executor's runtime, v2 and Stage 12 precompute Modal images and of the gateway's Modal image; before, setup-uv installed the newest uv release on every run and the Dockerfiles and Modal copied uv from the latest tag, and the Modal images now rebuild once from their uv_sync layer
- Required policyengine-observability 3.0.4 (>=3.0.4,<4) in the observability library, the entrypoint, the gateway and the executor, and locked it in the six locks that include it, where it is the only package that moves; 3.0.4 annotates its span and operation scopes' __exit__ and __aexit__ as returning Literal[False], so the services now open spans and operations with runtime.span and runtime.operation directly, and the policyengine_simulation_observability.scopes module, which only retyped those scopes for Pyright, is removed with its tests; a new observability library test fails if an older release is installed, Pyright still reports no errors in any package, and 3.0.3's fix, which keeps the recorded exception on the request.completed record and server span of a request that ends with an error outcome but passes no exception to end_request, is included
- Removed the None presets and None checks around span and operation blocks that only satisfied Pyright before policyengine-observability 3.0.4; the Stage 12 Modal functions run_single_simulation_segment_us, run_single_simulation_us, run_single_simulation_uk and coordinate_report return their result from inside the operation block, and the Stage 12 segment runner no longer sets the dispatched call, the collected payloads and the merged calculation to None before their spans or checks them afterwards, and returns the merge from inside its span; 3.0.4's scopes never suppress an exception, and each value comes from a function that never returns None, so the removed RuntimeErrors (returned no result, no call, no payloads or no calculation) could not be raised; new tests run each of those blocks through the scopes of the runtime the services build
- Enforced the file-length rule sim.quality.python-file-length, now that every tracked Python file is within its limit: its empty baseline and its downgrade section are gone, and its tier is metric rather than mechanical, because it measures a number against a threshold, with the at-the-limit and one-over fixtures as its below and above proof
- Moved the entrypoint's backend calls, response telemetry and comparison dispatch out of app.py (925 lines, now 583) into entry_runtime.py, which app.py re-exports and which still logs under the policyengine_simulation_entry.app logger; the routes stay in app.py, so FastAPI and ruff read their annotations as before; the 2,251-line deployment asset test file is split into seven test files and a support module named test_deployment_assets_support.py, the rules registry names each moved test by its new file, and its guard-test discovery now covers tests/test_deployment_assets*.py
- Moved the worker's credential setup, request year and policy parsing, and region resolution out of simulation_runtime.py (1,111 lines, now 651) into gcp_credentials.py, request_policy.py and region_resolution.py; simulation_runtime.py keeps dataset selection and loading, simulation building, local-area breakdowns and the run itself, which tests replace by name there, and re-exports the moved names, so every caller still imports them from simulation_runtime; the shared helpers _parse_year, _normalise_policy, _compile_interval_policy, _runtime_policy (now wrapper_policy), _resolve_region, _resolve_dataset_reference and _require_local_area_breakdown are now public, and the credential messages still log under the simulation_runtime logger; the 3,048-line output builder test file is split into seven test files and a module of shared fakes, all named test_simulation_output_*.py so the weighted-frame rule still checks them
- Split the artifact precompute (precompute.py, 931 lines) and the Stage 12 cache precompute (stage12_cache/precompute.py, 844 lines) each into planning, dataset-building and baseline modules, with the manifest and run_precompute left in the original module, which re-exports every public name, so the Modal precompute apps and their tests import from the same paths; the cache precompute's _scoped_planned_simulation and _baseline_identity are now public, and the worker validation imports scoped_planned_simulation from its new module; the 1,835-line precompute test file is split into four, and the cache precompute tests patch each name in the module whose code reads it
- Split the 4,709-line Stage 12 runtime test file into thirteen test files by behaviour (dataset loading, provenance, the single worker and its failures, aggregates, the coordinator and its failures, runtime store retries, failure records, cancellation, child state errors and the wait window) and three support modules for the shared builders, fake stores and fake child calls, whose helpers are now public; the other Stage 12 tests import them from those modules, every test keeps its name and body, and two parametrized cases are named after the renamed bundle helper
- Split Stage 12 report coordination (stage12_runtime/coordination.py, 1,091 lines) into modules for the report coordinator class, its child simulations' records, failures and cancellation, and the parent report's checks and claim, with coordinate_report and every public name still in coordination.py and child failures still logged under its logger; and turned the contract's stage12_execution.py (929 lines) into a stage12_execution package of modules for the shared field types and simulation input, report inputs and output plans, result artifacts, and comparison-run records, which re-exports every name from the same import path, with unchanged JSON schemas; models subclass the base models through the package path ruff.toml lists, so no ruff setting changes
- Split the gateway's endpoints.py (1,454 lines) into modules for the shared router and request helpers, route resolution from the active routing state, Modal reads of job metadata and routing, bundle payloads, and the job submission, job status and version routes, which register their routes in the same order, so the OpenAPI document is unchanged; endpoints.py re-exports every public name, the routes keep logging under the policyengine_simulation_gateway.endpoints logger, and the private helpers the new modules share are now public; its 1,801-line test file is split into five test files, with the shared expected-response helpers in fixtures/gateway_responses.py
- Split the routing publisher (src/modal/utils/update_version_registry.py, 1,584 lines) into a src/modal/routing_publisher package of modules for the bundle manifest, the routing state, routing plans and their publication record, the check that only serialized workflows write routing, Modal Dict access, plan publication, the legacy seed and the command-line options, and its 2,728-line test file into a tests/version_registry directory of nine test files with shared fixtures; update_version_registry.py keeps the command line, still runs with python -m src.modal.utils.update_version_registry and re-exports every public name; behaviour and output are unchanged, and the private helpers the new modules share are now public
- Removed the UK constituency and local-authority weight-matrix region fallback (_build_uk_weight_replacement_region, _require_certified_uk_weight_matrix and its Stage 12 call); each deployment rebuilds only the app for the current policyengine.py version, now 6.10.0, which routes those regions to the local-area dataset, and apps deployed for older versions are not rebuilt and keep their own code; on a bundle that does not route them, an area region is now an unsupported region
- Made UK-wide and nation-level runs on a policyengine.py bundle that routes UK area regions to a local-area release dataset (6.10.0) load only the national dataset and return null for constituency_impact and local_authority_impact, whose results come from a breakdown=local_areas run instead; on a bundle that does not route them, those runs still compute both from the national dataset, and Stage 12 leaves the same breakdowns out of the same reports
- Enabled every ruff rule (select ALL), ignoring only COM812 and ISC001, which conflict with ruff format, and the D203 and D213 halves of the mutually exclusive docstring pairs; complex functions, long parameter lists and magic numbers were split into smaller helpers and grouped parameters, each behind new characterization tests, across the contract and persistence validation, entry settings, app factory and Stage 12 adapter, gateway route resolution, Stage 12 coordination, workers, parity and qualification, the precompute and national reduce, the routing publisher and its command line, the release sentinel, the package update helper and the shared rules tool; Modal function, FastAPI route, Pydantic validator and command-line signatures and every OpenAPI document are unchanged; the contract library's batch-state builder and SPM selection resolver take their route values as one grouped argument, the simulation observability initializer drops a service_version parameter no caller passed, and no PLR0913 suppression is needed
- Enabled ruff's argument, idiom and pytest-style rules (ARG, ASYNC, B, C4, FBT, PD, PERF, PGH, PLW, PT, PTH, RUF, SIM); unused arguments are removed, underscored or explained, FastAPI auth dependencies use Annotated, re-raised errors keep their cause, and boolean options of in-repo helpers are keyword-only; OpenAPI documents are unchanged, and the shared rules tool's unittest tests are exempt from pytest-style rules; tests take the unused-argument rules (ARG001, ARG002, ARG005) as file-level exceptions, since their fakes and stubs mirror real signatures; best-effort telemetry and cleanup calls that swallow any error use contextlib.suppress, with the reason as a comment
- Enabled ruff's structure and import rules (INP, PLC, SLF, N, A, FAST, E); long lines are wrapped, deferred imports that Modal images, test seams, import cycles or heavy dependencies need carry a reason, script directories are declared to ruff as namespace packages, four internal exceptions gained an Error suffix, and published field names, OpenAPI documents and logged error types are unchanged; tests are also exempt from SLF001, INP001 and PLC0415; heavy or optional packages that load only inside functions are listed in ruff's banned-module-level-imports, which keeps them out of module-level imports (TID253) and lets their deferred imports go without a suppression, and the Modal utility programs take INP001 file-wide
- Enabled ruff's security, logging and debugging rules (S, T20, LOG, G, DTZ, ERA, TD, FIX, EXE); asserts outside tests became explicit checks, command-line scripts keep their printed output, test subprocess calls go through helpers, and every deliberate exception carries a reasoned suppression; the gateway's auth misconfiguration log no longer repeats its message, and the deployed-service tests share the unit-test ruff exemptions; tests, CI/CD scripts and command-line scripts take their deliberate exceptions as registered file-level ruff ignores instead of inline suppressions, and the rules guard rejects file-level ignores anywhere else
- Enabled ruff's exception rules (TRY, EM, BLE); exception messages are built before the raise, raises inside try blocks moved into helpers, and every deliberate catch-all or traceback-free error log carries a reasoned suppression; message text is unchanged, and error types change only in an operator script's two type checks
- Enabled ruff's docstring rules (D) and documented every module, class and function outside tests; published contract models and routes now carry these descriptions in their JSON schema and OpenAPI, with no structural schema change
- Enabled ruff's annotation rules (ANN) and annotated every function outside tests; test files are exempt from ANN, missing docstrings, magic numbers and bare-assert rules
- Enabled ruff's typing-only import rules (TC) and moved annotation-only imports under TYPE_CHECKING, keeping runtime imports for Pydantic models and FastAPI endpoints
- Listed policyengine.py's Simulation, pydantic-settings' BaseSettings and the contract's SingleYearMacroOutput as runtime-evaluated bases for ruff, imported SingleYearMacroOutput from the contract in the executor's compat models instead of through a re-export, and added executor and entrypoint tests that fail when ruff, reading a model's bases through its module's imports, would not treat a Pydantic model as runtime-evaluated, or when a model's annotations do not resolve
- Ran ruff check in CI with the first group of rule families (imports, pyupgrade and other safe auto-fixes) and fixed every finding
- Moved the multi-line `run` blocks of the simulation deployment workflows into single-line steps and tested scripts without changing their behaviour or outputs, leaving only the release-sentinel and routing-rollback blocks in the one-line `run` rule's baseline
- Moved multi-line `run` blocks in the PR, image smoke and client publishing workflows into single-line steps and tested scripts, tested the dependency-update scripts, fixed the shellcheck finding in modal-precompute.sh, and enforced the CI-script testing and shellcheck rules with empty baselines
- Added CODEOWNERS for the rule machinery, pinned CI's ruff to 0.15.22 with an explicit rule selection, and documented that agents never bypass branch rules
- Ran the Modal image smoke for Stage 12 persistence changes and added policyengine-fastapi to the PR test matrix
- Ran the full PR workflow and the Modal image smoke only on the lowest unmerged pull request in a stack, behind a new CI complete gate job that fails on the others

### Fixed

- Stopped trusting the compromised eMudhra (emSign) intermediate CA certificates; every lockfile now pins certifi 2026.10.19, which drops emSign ECC Root CA - G3, every Modal image upgrades Debian's ca-certificates package right after its base layer, and the Modal images and the Cloud Run entrypoint image set GRPC_DEFAULT_SSL_ROOTS_FILE_PATH so grpcio verifies servers against the operating-system CA bundle instead of the CA list compiled into it
- Built UK constituency and local-authority results with policyengine's disclosure-controlled compute_uk_geography_disclosure instead of the deprecated, unprotected functions, in one release nested in regions and the nation; an area that rests on fewer than 10 survey households, is dominated by one, would be recovered by subtraction, or has a non-positive baseline income is left out of the list, so small areas no longer show exploding relative changes such as +1372% for a £192 loss
- Rebuilt the daily dependency update's branch from main on every run and replaced the remote branch with a lease, instead of merging main into the open update PR's branch, which mixed two uv.lock resolutions into locks uv could not parse; the push is skipped when the branch already holds the update, and the open update PR is reused with a rewritten description
- Kept the policyengine.py updater trying to inspect a new release for about ten minutes instead of 90 seconds, and refreshed uv's cached package index on every attempt and on each retried lock, so a release dispatched before PyPI serves it is no longer skipped
- Preserved bounded reform stop dates in UK and US simulations while retaining current-law baseline artifact reuse
- Resolved PolicyEngine-managed regional datasets using bundled data versions instead of release-manifest commit hashes when loading from GCS
- Added a Modal app-release bundle backfill for missing data artifact revisions
- Ensured Stage 12-only deployments run authenticated candidate tests and verify every required deployment phase before reporting success
- Allowed Cloud Run stable endpoint checks to wait for documented traffic propagation before restoring the previous revision
- Added a dedicated read-only Hugging Face credential for private UK runtime datasets, validated it before synchronization, and tested its worker configuration
- Accepted a UK dataset without area codes only when the policyengine.py bundle routes constituency and local-authority regions to another dataset, and kept requiring area codes on every constituency and local-authority run
- Raised a clear error, never an omission, when a UK constituency or local-authority breakdown is built over a dataset without area codes
- Resolved UK constituency and local-authority regions by name or by GSS code in any case once policyengine.py routes them, as row filters from its region registry, so policyengine-api's constituency/{name} and local_authority/{name} requests keep working without weight matrices, and the 17 districts replaced in April 2023 are unsupported regions
- Made the executor and Stage 12 image smokes check the routed dataset's area codes, and that its household table has all four columns the area outputs read (reading only the column names), downloading it with the Hugging Face credential, when the installed UK default carries none, and stopped Stage 12 copying area codes for a routed UK national or nation-level report, whose aggregate leaves the two area breakdowns out
- Released each Stage 12 database session after its operation instead of holding pooled sessions through calculations, retried opening each Stage 12 coordinator and worker database connection that the pooler refused without ever retrying a statement or commit, and reported Stage 12 failures to telemetry before recording them in the database so a failed write cannot hide the original error
- Accepted a null SPM provenance in Stage 12 aggregate artifacts, so UK and other reports without SPM calculations are saved, while every supplied provenance record is still validated
- Recorded a redacted, bounded Stage 12 failure cause naming the exception, failing stage, simulation role and message instead of only the exception class, and kept a failed worker's recorded cause on its simulation and report
- Gave Stage 12 baseline and reform simulations one shared wait window that opens when the coordinator starts and fits inside the coordinator's Modal timeout, and cancelled every unfinished simulation, recording it as failed with simulation_cancelled, when a simulation fails, the window closes, or the coordinator fails after starting a simulation
