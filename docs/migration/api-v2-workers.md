# API v2 Modal worker foundation

Companion change identifier: `api-v2-workers`.

This change implements the simulation-service portion of the API v2 plan
defined in `PolicyEngine/policyengine-api`. It does not change the public
simulation submission or polling contracts.

## Service ownership

- The Cloud Run Simulation Entrypoint keeps its current production adapter,
  which forwards submissions and polls to the existing Modal HTTP routing
  service. Responses from that path remain authoritative.
- API v2's household, report and simulation routes read only a separately
  stored v2 version manifest and call separately named v2 Modal functions
  directly.
- Invocation context carries both the logical deployment environment used for
  records and artifact paths (`staging` or `production`) and the Modal
  environment used for function lookup (`staging` or `main`). Production child
  simulations therefore resolve in Modal `main` without relabeling durable
  records as `main`.
- One v2 report-coordinator invocation starts baseline and reform as distinct
  single-simulation calls, then checks both calls with nonblocking result probes
  on every polling pass.
- An eligible US national single-simulation call starts 20 region-group
  calculation calls and merges their typed Parquet results. Because baseline
  and reform are separate and start before either is awaited, an eligible
  report starts 40 region-group calculation calls. These are invocations;
  Modal may reuse a warm container for more than one invocation.
- The report coordinator has a Modal `max_containers` value of 118, more
  reports at once than the 100 API v1's simulation worker runs: one US
  nationwide district map's 51 state reports, three budget windows at ten
  years each, and 37 other reports. Each country-specific single-simulation
  function has 236, both simulations of every coordinator call; the
  simulation runs and cliff calculations the simulation service starts
  directly share those containers. The separate US
  region-group function has 1,000: 50 split US simulation calls at once,
  from reports, direct runs and cliff calculations alike, which is the
  segments of 25 US national reports when nothing else is split. Beyond
  that a segment waits for a free container, and the wait comes out of its
  simulation worker's timeout.
  These are per-function limits, not one shared quota.
- API v2 owns its partition, request and result models, orchestration, merge,
  and cache implementation. It does not import the corresponding v1 modules.
- The v2 functions write canonical private artifacts and record their
  results in API v1's run and result tables through the shared SQLAlchemy
  persistence package (see "Detailed-save calls on the run tables"). They do
  not create user associations.

The existing Modal routing service, its versioned executor applications, and
its v1 routing manifest remain deployed and unchanged throughout this change.

## Cross-repository ownership

`PolicyEngine/policyengine-api` is the only schema authority for the tables
the API v2 workers use. This repository owns the strict runtime request,
artifact, and data-transfer models used by the API v2 workers. Changes that
affect both repositories require coordinated review; no generated
cross-repository contract file is checked in or consumed at runtime. This
repository must not define SQLModel tables or an Alembic migration. It
contains SQLAlchemy mapped classes and typed statements only; raw SQL,
SQLAlchemy textual SQL, DBAPI cursor execution, runtime DDL, metadata
creation, and a competing migration chain are prohibited.

## Release and deployment constraints

- The selected PolicyEngine.py release's packaged `.py` bundle manifest is the
  sole source of country-package names and exact versions, data-package names
  and versions, default dataset identities and URIs, artifact revisions, and
  supported alternatives.
- Environment variables, workflow inputs, command-line values, and installed
  distribution inspection may only assert expected bundle-derived values.
- V2 application names, manifest storage, publication configuration, reader
  configuration, and in-process cached state must be distinct from v1.
- Publishing or rejecting either manifest must leave the other manifest and
  its selected applications unchanged.
- V2 worker object access uses the already-provisioned separate
  `policyengine-v2-worker-gcp-credentials` Modal secret. The worker application
  does not receive the existing general GCP credential secret. The credential's
  service account can read and write its environment-specific API v2 artifact
  bucket and simulation output bucket. A conditional IAM binding separately
  permits it to read
  `constituencies_2024.csv` from `policyengine-uk-data-private`; deployment
  validation downloads that lookup file using the worker credential. API v2
  local-authority output uses packaged metadata and does not require access to
  `local_authorities_2021.csv`.
- API v2 uses a dedicated environment-specific cache bucket named by
  `V2_PREBUILT_CACHE_BUCKET`. Its object keys and manifest namespace are separate
  from the v1 precompute store. The same restricted worker credential can
  create, read, and delete objects in this cache bucket.

Any genuinely one-time provisioning sequence must be implemented in a bounded
disposable script before execution and removed after the resulting state is
verified. Operations required for repeatable deployment, recreation, rollback,
or disaster recovery remain in maintained automation.

### Provisioning classification

API v2 currently requires no genuinely one-time provisioning operation. The
following operations are repeatable and therefore belong in maintained
automation or infrastructure configuration:

| Operation | Maintained owner |
| --- | --- |
| Build and deploy each versioned v2 Modal application | Simulation deployment workflow |
| Build and verify the API v2 dataset and baseline cache | Simulation deployment workflow |
| Create or update the separate v2 manifest storage object | V2 manifest publisher |
| Configure the v2 manifest reader | Cloud Run deployment workflow |
| Create the private report-artifact, simulation output and cache buckets and their policies | Infrastructure configuration |
| Deliver the simulation service role's database secret to Cloud Run | Simulation deployment workflow |
| Grant private-object access only to the Modal runtime | Infrastructure configuration |
| Attach named runtime secrets without exposing their values | Simulation deployment workflow |
| Recreate any API v2 service or storage resource after loss | The same deployment and infrastructure automation |

Every deployment's integration and promotion jobs wait for storage
configuration, v2 worker validation, and separate v2 manifest publication to
succeed. A failed API v2 deployment therefore prevents promotion of the
Cloud Run revision.

Every deployment, in both the `beta` and `prod` jobs, validates its
pre-provisioned environment-specific resources, deploys and validates the
separate v2 Modal application, publishes the separate v2 manifest, and deploys
a Cloud Run revision that reads it. The `prod` job runs only after `beta`
succeeds. Production prerequisites must therefore be provisioned and verified
before merging; missing production prerequisites are a deployment failure.

Existing environment, domain, and production-service resources are inputs to
API v2 rather than resources this change provisions. If implementation later
reveals an operation that is genuinely required only once, work must pause
until its bounded disposable script, target checks, secret references, and
verification output have been reviewed. The script is removed only after the
created state is independently verified.

## Deployment validation

Before deploying, the simulation workflow verifies required Secret Manager
access and performs separate create/read/delete checks in the private
report-artifact, simulation output and cache buckets. The temporary objects
are deleted in the normal path and by exit cleanup after a failure.

## Where output files are kept

| Files | Bucket, named by the GitHub environment variable | Object key | Retention |
| --- | --- | --- | --- |
| The planned inputs of a detailed-save call | `V2_RUN_INPUT_BUCKET`, one bucket in each environment | `<artifact_prefix>/...` | Deleted 30 days after it is written |
| The simulation output files of a detailed-save call | `V2_SIMULATION_OUTPUT_BUCKET`: `policyengine-v2-staging-simulation-outputs`, `policyengine-v2-production-simulation-outputs` | `simulation-runs/<environment>/<country>/<simulation_run_id>/output-<SHA-256>.parquet` | Never deleted; moved to Coldline 90 days after it is written |

A detailed-save call names API v1's runs (see "Detailed-save calls on the run
tables"). Each of its workers writes its
simulation output file to the simulation output bucket, keyed by its
simulation run, and records that URI as its simulation run's `output_uri`. The
coordinator reads the file back from there to aggregate it, and a later report
run can reuse a succeeded simulation run's file. The key names the file's
SHA-256, so a worker Modal restarts can store other bytes beside its earlier
attempt's file, and identical bytes reuse the object. A report run writes no
aggregate file: its result is in the result tables.

A detailed-save coordinator or worker without `V2_SIMULATION_OUTPUT_BUCKET`
fails with a `ValueError` naming the variable before it claims anything; it
never writes the file to the artifact bucket, which would delete it after 30
days, and the store refuses a simulation output bucket equal to the artifact
bucket.

The deployment's API v2 secret-sync step copies the environment's
`V2_SIMULATION_OUTPUT_BUCKET` GitHub variable into the
`policyengine-v2-worker-buckets` Modal secret, beside `V2_RUN_INPUT_BUCKET`,
and every v2 function receives that secret. The
infrastructure validation requires the name to identify the environment and to
differ from the artifact bucket, and writes, reads back and removes a canary
object under `simulation-runs/_deployment-validation/<environment>/` with the
worker's credential. Worker validation fails when the secret lacks the
variable. The workers write both buckets with the service account whose key
the `policyengine-v2-worker-gcp-credentials` Modal secret holds, which the
`V2_WORKER_SERVICE_ACCOUNT` GitHub variable names, and which has
`roles/storage.objectUser` on each.

### Deployments that change where output files go

A report run reaches the v2 application of the .py version its request names.
API v1 names none yet when this is written, and such a request reaches the
application that the manifest's default version names. An application's
name comes from its .py version alone, and a deployment runs `modal deploy` before its
checks, so it replaces an application of the same .py version in place before
any check. That gives these cases:

- **A deployment of this change with a newer .py version than the default's.**
  It adds a new application and moves the default to it only after every check.
  Until then report runs keep reaching the previous application, which writes
  their simulation output files to the artifact bucket, where they are deleted
  after 30 days.
- **A deployment of this change with the default's .py version.** Its
  `modal deploy` replaces the default's application before any check, so new
  calls write their files to the simulation output bucket from then on. The
  secret-sync step, which runs earlier in the same job, has already added
  `V2_SIMULATION_OUTPUT_BUCKET`.
- **A deployment from an earlier commit.** Its secret-sync step replaces the
  whole bucket secret without `V2_SIMULATION_OUTPUT_BUCKET`, under the older
  name that commit's workers read. Workers that read
  `policyengine-v2-worker-buckets` keep their settings, because such a
  deployment never writes that secret; the cases below are about workers
  that read the older one.
  - At the .py version of an application from this change, its `modal deploy`
    puts the earlier code back in that application. Report runs reaching it
    then succeed and write their files to the artifact bucket. They fail with
    the `ValueError` only between the secret sync and the `modal deploy`, while
    the application still runs this change's code.
  - Applications of other .py versions from this change or later keep this
    change's code, so report runs reaching them, for example before the
    deployment moves the default, fail with the `ValueError` until a deployment
    from a later commit restores the variable.

  The rollback workflow does not change API v2, so only such a deployment
  does this.

Runs that succeeded before this change, and report runs in the cases above,
name files in the artifact bucket. So a succeeded simulation run can name a
file that no longer exists: reusing succeeded simulation runs' output files
must treat a run whose file is gone as not reusable.

## Detailed-save calls on the run tables

The detailed-save API's reports and simulations are calculated on API v1's run
tables alone, as the Modal worker role. The household functions work the same
way on `household_jobs`.

**A report run.** The simulation service finds or creates by definition key,
in one transaction, the `simulations` and `reports` rows, a `simulation_runs`
row for the baseline and one for the reform (pending, with no `modal_call_id`;
or a run of the same simulation on the same versions that it joins, which may
have succeeded already), and the `report_runs` row naming both (pending, with
no `modal_call_id`, or a run on the same versions that it joins). For a report
run it created, it then starts the manifest's `report_coordinator_callable`
(`coordinate_report`) with two arguments; a joined report run gets no call:

- the report input, a `ReportExecutionInput` whose `evaluation_id` is the report
  run's ID and whose baseline and reform `simulation_execution_id`s are their
  simulation runs' IDs;
- a `RunCallContext` whose `report_run` names the report run and both
  simulation runs, whose `simulation_callable` is the country's
  `single_simulation_callable`, and whose `artifact_prefix` names the report run.

Once Modal accepts the call, the service records its call ID on the report run
while it is still pending with no call, and fails the run if Modal refuses the
call. The service never records a call on, or starts a worker for, a simulation
run that a pending or running report run names: those are the coordinator's.

The coordinator claims the report run under its own Modal call ID, then checks
the input against it: a report input or prefix naming other runs, or a report
run row naming other simulation runs, fails the report run with
`report_run_input_mismatch`. If a worker it starts finds its run held by
another call, the coordinator waits for that run instead (see "Shared
simulation runs" below). It uses the stored output of each simulation run
that already succeeded (see the joined runs above), fails the
report run with the run's own recorded failure if a run it must calculate
already failed (`simulation_run_failed` if it recorded none), and starts a
worker for each other one with a context naming only that
simulation run (`simulation_run_id`). It aggregates both outputs and completes
the report run with its result rows. A report run may name one simulation run
as both its baseline and its reform, as a report comparing a simulation with
itself does; both inputs then carry that run's ID and the same policy. The
coordinator starts one worker for it, or reads its stored output once, uses
that output as both sides, and stores the run's poverty and inequality rows
once. It returns
`{"report_run_id", "status"}`, or the same marked `deduplicated` without running
when another call holds the report run or it has finished.

**A simulation run on its own.** The service finds or creates by definition
key the `simulations` row and its `simulation_runs` row (pending, no call, or
a run on the same versions that it joins, which gets no call). For a run it
created, it starts the country's
`single_simulation_callable` with a `SimulationExecutionInput` (role
`standalone`, no output plan, `evaluation_id` and `simulation_execution_id`
both the run's ID) and a context naming the run in `simulation_run_id`, with
an `artifact_prefix` that contains the run's ID (for example
`run-inputs/<environment>/<YYYY>/<MM>/<simulation_run_id>`), and records the
call as for a report run. A prefix without it fails the run. The worker plans the simulation's
outputs with its stored plan, as it does for each simulation of a report run
(below).

**A re-run.** The service re-runs a stored report or simulation with the same
two calls, by run ID. A simulation's re-run, which takes no `force`, joins
the simulation's run on the request's versions, catalog version and year that
hasn't failed and wasn't forced, which gets no call, or else creates one. A
report's re-run, for a report created by key and unless forced, joins the
report's run on the request's versions the same way, or else creates the
report's new run naming each side's simulation run on those versions, found
or inserted (C1 · 24's answers 3 and 8); a forced re-run, and every re-run
of a report created before keys, creates an extra run on a new run of each
side, all marked forced. The new runs record the
catalog version, dataset and region of the request's .py version's catalog;
the `simulations` and `reports` rows are unchanged. A budget-window report's
re-run joins or creates a `budget_window_runs` row with a report run per
year, each on its year's own simulations, a new one started as a new
window's first years are. The coordinator and workers claim and calculate them as
they would a new record's: nothing on the Modal side tells a re-run apart.

**Each worker** claims its simulation run under its own Modal call ID: a pending
or running run that records no call or its own. It records its output file, or
its failure, only while it holds the run running. It returns the output's
`SimulationArtifactDescriptor`; for a run that already succeeded it returns the
stored output's descriptor without calculating, and for a run another call
holds, or one that failed, it returns `{"deduplicated": true,
"simulation_run_id", "status"}`.

**A simulation run's cliff result** (C1 · 24, answer 4b). Each simulation run
can have one cliff result, its cliff gap and cliff share, which every report
naming the run reads: a row of API v1's `cliff_impacts`, one per
calculation. The simulation service inserts it pending when a report's
create or re-run asks for cliffs (`include_cliffs`, C1 · 39) and the run has
none that hasn't failed, starts the country's simulation worker
(`SimulationWorkerUS.run_single_simulation_us` or
`SimulationWorkerUK.run_single_simulation_uk`) with the run's own
simulation input, built as a standalone run's, and a context naming the row
(`RunCallContext.cliff_result_id`, left out of a context that names
none, which older workers refuse), and records the call. The worker
claims the row as a run is claimed, and refuses, failing it with
`cliff_result_input_mismatch`, an input that is not the simulation of the
row's run on that run's year and versions; the calculation then checks those
versions are the installed bundle's, so a result never comes from other
versions than its run's. It plans the simulation with the country model's
default columns and .py's three cliff columns (`resolve_cliff_output_plan`),
calculates it again from its dataset and policy, since `cliff_gap` reads
marginal tax rates, which recalculate each household's net income with extra
earnings, and writes .py's cliff gap (the weighted sum of `cliff_gap`) and
cliff share (the weighted count of people `is_on_cliff` over the weighted
count of `is_adult`) only while it holds the row; a calculation with no adults
fails with `cliff_share_undefined`. A US national calculation is split into
the 20 region groups whenever its run's own calculation would be
(`should_segment_cliff_calculation`): each person's cliff columns depend only
on their own household's calculation, each group keeps its households'
weights, and the share is taken once, from the merged rows. A second start,
or a row another call holds or that finished, calculates nothing and returns
`{"deduplicated": true, "cliff_result_id", "status"}`; the call that completed
it returns its values again when Modal restarts it. A failure fails the row
with its redacted cause; the stuck-run sweep fails one whose call ended
without an outcome, and a failed row never counts, so the next request starts
another calculation. The worker writes nothing to the simulation run, its
output file or any report run. API v1's revision that adds
`cliff_impacts` must be applied in an environment before this release deploys
there: the stuck-run sweep lists the table on every pass, and the service's
`/ready` privilege check names it.

**What a simulation run stores** (C1 · 24, answer 4). A run's output file
depends on its simulation alone, never on a report naming it
(`resolve_simulation_output_plan`): every column that doesn't depend on the
other side, the area columns on the local-area dataset and the US budget
columns; the labour-supply response columns only when the simulation's own
policy turns a response on; in the US, the two inputs .py's labour-supply
output reads from either side (`self_employment_income`,
`weekly_hours_worked`); and never the cliff columns, so a US national run keeps
its region-group split. The `household_income_decile` column of a split run
holds tenths ranked inside each region group, because the country model ranks
only the households it calculates. Only the labour-supply figures by income
tenth read that column. A report for the whole US therefore ranks both sides'
tenths again, over all the households of each side, before it reads them
(`build_aggregate_report`), whether the file is new or reused. Cliffs are
a calculation of each simulation run of
their own (above), so the simulation service never asks a coordinator for
them: a report run asking for them (`include_cliffs: true`) would fail before
any worker starts, with `cliff_impacts_unavailable`, and touch none of its
simulation runs. The
coordinator starts each worker with its simulation alone, before it loads the
country model, and the worker plans the simulation's stored plan itself. The
coordinator then resolves the same stored plan for each side, to check the
worker's output, and keeps the report's own plan, from its pair, for what the
aggregation reads. A reused or waited-for file must hold what the report reads
from its side (`side_read_plan`); a side that stores no responses the report
reads is read with them as zeros. A run that succeeded before this rule, under
a report's plan, is reused when it holds what the new report reads from it,
and refused (`reused_simulation_output_incompatible`) otherwise. The
precomputed US baselines are planned the same way, so a report run's
current-law baseline finds its precomputed files. A US baseline whose policy
sets labour-supply parameters and nothing else finds them too. The country
model measures each response against current law, so such a baseline has
current law's figures and no response. Its worker calculates current law, as
planned for an empty policy (`current_law_equivalent`), and adds the response
columns its own stored plan names, as zeros, so its file holds the same columns
as before. A baseline that sets any other parameter, and every UK baseline, is
calculated with its own policy.

**Shared simulation runs.** Identical requests share simulation runs, so a
report run may name a run another report run's worker is calculating (C1 · 24,
answer 5). The coordinator starts a worker on each run that is pending with no
call, whichever report run created it: the worker's claim lets one call hold
the run, and a second worker returns `deduplicated`. It waits for a run that is
pending or running under another call, without cancelling or releasing that
call: it probes the call, and once the call has ended reads the run again. A
run that succeeded is read from its stored file and checked as a reused run is;
one that failed fails the report run with its recorded failure; one still
unfinished under the call that ended is failed while it still records that call
(`fail_simulation_run_held_by`, `modal_call_ended`), so every coordinator
waiting for it stops. Each waiting report run holds a coordinator container
(100 at most) while it waits, within its own wait window.

**Interrupted worker inputs.** Modal runs a worker container's inputs one after
another in one Python process, and a cancellation can stop an import partway
and leave the process unable to run later inputs. A simulation worker or
segment whose input ends in a `BaseException` that is not an `Exception`, such
as Modal's `InputCancellation`, therefore asks Modal to send its container no
further inputs (`modal.experimental.stop_fetching_inputs`, in
`src/modal/interrupted_inputs.py`), then raises the same exception. This covers
the whole input, the call's observability setup and shutdown included, since a
restored container's first input imports the telemetry libraries during that
setup. The next input starts in a new container, which for a worker class is
restored from the memory snapshot. A pre-emption's `KeyboardInterrupt` sends no
request, since Modal shuts that container down itself. A failed request is
logged to the container's standard error, which Modal's logs attribute to the
call: by then the call's observability runtime has shut down, or never
started.

**Pre-emption and cancellation.** Modal runs a pre-empted call again under the
same call ID, and each claim lets that call resume. A pre-empted coordinator
records nothing and cancels no worker; the restarted coordinator waits for each
run an earlier worker holds, as for any run another call holds. A failed or
cancelled coordinator fails its report run only: its workers finish, and their
outputs stay reusable, since other report runs may name their runs. A worker's
run is failed by its coordinator only for its own failure, while that worker
holds it. The stuck-run sweep judges the run tables only, leaves a simulation
run to the coordinators of the unfinished report runs naming it, and never
fails a run whose call Modal still reports pending, which includes a
pre-empted one, before the run's maximum age of 24 hours. That age limit
fails a simulation run that records a call whatever report runs name it,
since new ones may keep joining a run whose call Modal never ends; a run no
call has claimed waits for the report runs naming it, as a budget window's
later year does for the earlier years.

**Applications deployed before this change** reject both calls before writing
anything: their `coordinate_report` requires an evaluation record, and their
context model refuses `simulation_run_id`. Modal accepts the call, which fails
at once, and the run stays pending with its call recorded until the sweep fails
it (`modal_call_ended`), at least ten minutes after its creation. A call
reaches such an application only while the request or the manifest's default
names one: during the deployment of this change, if it adds a newer .py
version, until it moves the default to it, or while a request names an older
application. The release validation calls the worker images' validation
functions and the household functions, not the coordinator or the economy
workers, so it does not catch such a mismatch; a staging economy report run on
each staging deployment would.

### Budget windows

A budget-window report compares the same baseline and reform in each year of a
window of 1 to 75 consecutive years. It is an economy report whose
`budget_window_size` is the window's length. Its calculation is one
`budget_window_runs` row, and each year is a report run naming that row and
the year, with its own simulation runs of that year, so a year can reuse a
single-year report's runs, and the reverse.

- **Creating and starting.** The simulation service finds or creates the
  window and its window run by key, in one transaction; a window run it
  creates names every year's report run, each on its year's simulation runs,
  found or created, and every run it creates is pending with no call. For a
  window run it created, it then starts the earliest years within one ten-second wait for Modal, counted from the first start;
  a later year not confirmed within it is deferred (`YearStartDeferred`)
  and waits for a started year's coordinator. The contract's
  `year_calculation` derives each year's coordinator
  input and context from the first year's: only the year, its three runs, the
  artifact prefix (`report_run_artifact_prefix`) and the call's creation time
  differ.
- **At most ten at once.** `BudgetWindowStore.advance_window` locks the
  window run's row, then starts the earliest waiting years (pending with no
  call) until ten are under way (running, or started with a call recorded),
  recording each call while the year is still pending with no call. The lock
  makes advances that run at once start each year once; a year a duplicate
  call reaches is claimed by only one call.
- **Each year's coordinator.** `coordinate_report` runs every call through
  `coordinate_window_year`. It looks the year's window up once, marks the
  window running and advances it before the coordinator runs, so that years
  the simulation service left waiting start without waiting for a year to
  end, and advances the window again once the coordinator returns, fails or
  is cancelled. Each advance starts the next years in the same application,
  by `ModalYearStarter`, or finishes the window. A pre-emption skips the
  advance at the end; the restarted call advances when it begins and when it
  ends, even when it finds its year already finished. A year whose own call
  was never recorded (Modal accepted it after the simulation service stopped
  waiting, or the advance that started it couldn't be written) still counts
  as waiting, so an advance before its claim may start it again: the new
  call calculates the year and the first returns `deduplicated`. A report run outside any window makes no window writes, and
  a failed window write never changes the year's own outcome.
- **The window's outcome.** A failed year, or a start Modal refuses, fails the
  window, its waiting years and their unstarted simulation runs, and no
  further year starts; years already started run to their end. A start whose
  year its own call claimed meanwhile counts as started, and a deferred
  start fails nothing. Once every
  year has succeeded the window succeeds.
- **The stuck-run sweep.** It leaves a waiting year of an unfinished window to
  the window, counts a year started later from when its call was recorded,
  fails the window when it fails one of its years, and settles a window that
  nothing has changed for ten minutes with no year under way: from its years
  when they have all ended, or as stalled (`budget_window_stalled`) when years
  are still waiting.

The coordinator may run 118 calls at once (one US nationwide district map's
51 state reports, three windows at ten years, and 37 other reports), so
each simulation worker may run 236. The US segment function's 1,000 holds
50 split US simulation calls at once, from reports, direct runs and cliff
calculations alike: one US national window at ten years starts 400 segment
calls, so three at once start 1,200, and the segments beyond 1,000 wait,
the wait counting against their simulation worker's timeout.

## Report output planning

The Modal report coordinator resolves one immutable, strongly typed output
plan for the complete API v2 report after starting its workers, which plan
their own outputs. The
plan records the requested aggregate profile, whether cliff analysis was
requested, whether either policy activates labor-supply responses, and the
required columns for every country-model entity.

The resolver constructs data-free planning `Simulation` objects and invokes
the output-configuration functions supplied by the pinned PolicyEngine 5.2.0
bundle. For US reports this includes the budgetary-impact variables; both
countries use PolicyEngine's conditional cliff and labor-supply configuration.
Planning never loads a dataset or executes a simulation. The former
`variables=("*",)` internal marker is not an output expansion mechanism and is
no longer used.

A report run's coordinator gives each child its simulation alone, and the
child plans its stored plan itself
(`resolve_simulation_output_plan`), which the coordinator also resolves for
that side. Each child adds its plan's additional variables before calling
`Simulation.ensure()`, then verifies that every planned entity and column is
present before writing its Parquet artifact. The artifact descriptor records a
digest of the plan. After both calls complete, the coordinator checks each
artifact's plan digest against the stored plan it resolved for that side,
and validates
both loaded Parquet schemas against the report's plan, with any labour-supply
response a side doesn't store read as zeros, before it runs aggregate
calculations. Extra columns are permitted; missing planned columns
fail the report run.

The plan distinguishes calculated variables from columns copied directly from
the source dataset. UK geographic reports require the household columns that
the constituency and local-authority outputs read (`UK_AREA_DATASET_COLUMNS`):
`constituency_code_oa`, `la_code_oa`, `region_code_oa` and
`source_household_id`. Workers do not request those columns as calculated
PolicyEngine variables, but they must be present in each materialized artifact;
otherwise validation fails before geographic aggregation begins.

The exception is a UK national or nation-level report whose bundle routes
constituency and local-authority regions to another dataset. Its national
dataset may carry no area codes, so the plan copies none, and its aggregate
leaves the constituency and local-authority breakdowns out. API v1's national
run leaves them out too: both decide with `uk_area_breakdowns_omitted`. API v1
computes those breakdowns in a separate `breakdown: "local_areas"` request on
the routed dataset.

A UK-wide or nation report on that routed dataset, the local-area dataset, is
an ordinary detailed-save report: the simulation service names that dataset in
both simulations' provenance, and no field marks the run. Its simulations load
the local-area dataset in place of the region's own, keeping the region's
scoping, and check the area columns as it loads; the plan copies
`UK_AREA_DATASET_COLUMNS` for them; and the aggregate keeps both area levels,
with each level's withheld codes (`constituency_withheld_codes`,
`local_authority_withheld_codes`) from the same disclosure pass, which the
report run stores as `withheld_area_codes` rows beside its full results.
Disclosure control may withhold every area of a level, but a run whose
disclosure pass estimated no area of a level fails
(`report_coordination_failed`), so a succeeded run always has area or
withheld-code rows for each level. All three decide by
`calculates_on_local_area_dataset` (`run_execution/local_area_datasets.py`),
on the same routing rule as `uk_area_breakdowns_omitted`.

Aggregation uses the retained output tables without rerunning either model.
The precomputed baseline and reform simulations retain their original policy
metadata so PolicyEngine can correctly recognize conditional labor-supply
analysis. `include_cliffs=true` is supported by this path and is carried through
both output planning and aggregation.

For US SPM calculations, each child artifact stores one compact
`spm_provenance` receipt inside its calculation metadata. The coordinator
validates the requested selection against the forecast, scenario, geography,
county-vintage, and date fields in that receipt, then publishes only the
combined `spm_provenance` object in the completed report. Completed results do
not contain a sibling `spm_config`; the receipt is the sole source of resolved
SPM configuration. Request payloads still accept the partial `spm` selection
and resolve omitted options from the certified bundle before execution.

### Temporary UK local-authority display metadata

API v2 detects the local-authority boundary configuration from the complete
source dataset before applying any requested regional scope. It examines the
dataset's `la_code_oa` values: the 17 predecessor English authorities identify
LAD22, while `E06000063` through `E06000066` identify LAD23. A mixed boundary
configuration, an unknown code, or a dataset without a distinguishing code
fails the API v2 run. Dataset names and release labels do not select a
boundary version, and there is no fallback to the newest known configuration.

The executor temporarily packages three resources under its expandable
`static_runtime_files/uk_local_authorities/` directory. The v2 Modal image
copies that directory explicitly because Modal's Python-source layer does not
include non-Python files by default:

- one common `code,name` file, `names.csv`, containing the union of supported
  authority codes;
- one `code` file, `codes_lad22.csv`, listing the 374-authority LAD22
  configuration; and
- one `code` file, `codes_lad23.csv`, listing the 361-authority LAD23
  configuration.

The two code lists replaced `coordinates_lad22.csv` and
`coordinates_lad23.csv`, which also gave each authority an integer map
position (`x` and `y`). Results no longer carry a map position, so the
executor no longer ships one; the code lists keep exactly the codes those
files listed.

The Enhanced FRS geography is LAD22: its 2021 output areas are crosswalked to
2022 local-authority boundaries. The output-area vintage does not make the
local-authority boundary version LAD21. Names are attached only after numeric
local-authority impacts have been calculated; these resources never assign a
household to an authority.

The detected boundary version is stored as typed metadata in both child Parquet
artifacts. The coordinator requires baseline and reform to agree before it
enriches the aggregate output. Existing non-API-v2 calculations continue to
use the existing GCS lookup and are not changed by this path.

This resource ownership is temporary. A future boundary version must add its
codes to the common names file, add a distinct code file, and register a typed
detector definition. Results carry no map positions, which the app draws from
its own layout files, and Stage 14 or later work should remove these temporary
executor resources when the authoritative v2 report architecture replaces
them.

## US segmentation and baseline cache

Segmentation applies by default to each simulation that describes a US
national society-wide calculation and whose own output plan does not require
cliff analysis. A simulation whose policy turns a labor-supply response on is
split too: each person's response depends only on their own household, through
its income and marginal tax rates before and after the policy, and on
elasticities that don't depend on other households.
`segmented=false` selects the single-container calculation explicitly.
Subnational US calculations and a report's cliff analysis also use the
single-container path. A UK-wide calculation is split by the same rules,
into the groups of constituencies that `UK_REGION_GROUPS`
(`prebuilt_cache/partition.py`) lists for its dataset (20 on the UK-wide
dataset, 40 on the local-area dataset), on the `SimulationSegmentWorkerUK`
class; UK nations, constituencies and local authorities, and reforms of
parameters under `UK_UNSPLIT_POLICY_PREFIXES`, use the single-container path.
A UK part is calculated only on data that carries what the split relies on
(`run_execution/uk_part_data.py`: the UK totals on every household, two stored
person columns, households in ascending `household_id`, and a constituency
one of the parts names on every household), and fails otherwise. A simulation run's own cliff
calculation is the exception: it is split whenever its run's own calculation
is (`should_segment_cliff_calculation`), and its cliff gap and share are taken
from the merged rows. `segmented=true` is accepted, but it does not override
those eligibility conditions. A US national simulation run
started on its own (role `standalone`) is segmented by the same rule. It never
uses the precomputed baseline files, which serve only a report run's
current-law baseline, so it calculates all 20 region groups. A US baseline that
sets only labour-supply parameters counts as current law here ("What a
simulation run stores", above).

The API v2 coordinator still persists only two logical simulation records:
one baseline and one reform. Each eligible logical simulation call performs
the following work independently:

```text
logical baseline or reform simulation
        |
        +---- start 20 US region-group calculation calls
        |
        +---- collect and validate all 20 results
        |
        +---- concatenate entity rows and reject duplicate identifiers
        |
        +---- write one logical simulation artifact and update one record
```

Region-group calls do not write database rows or private report
artifacts. They return compressed, dtype-preserving data to their logical
simulation parent. The parent validates the result role, partition index,
region membership, content digest, entity schemas, column dtypes, and unique
entity identifiers before merging. A missing or failed region-group call fails
that logical simulation. The parent makes a best-effort cancellation request
for every calculation call that it already started.

The report coordinator observes baseline and reform together rather than
blocking on one role first. On the first failure, it fails the report run
with the failed simulation run's own recorded failure, without waiting for the
other worker. It never cancels a worker: a report run's simulation runs may be
other report runs' too, so a started worker finishes its run, whose output
later reports reuse. A segmented worker checks its simulation run during
bounded waits; once the run was failed, or no longer records its call, it
cancels all region-group calls it owns and exits. Modal does not cancel
spawned calls recursively.

Both simulations share one 4,800-second wait window, the longest simulation
worker timeout. It opens when the coordinator starts, so the coordinator's own
setup, including loading the country model and starting both workers, comes
out of that window and not out of the time it needs afterwards. When the
window closes, the report run fails with `simulation_wait_timeout`, and the
unfinished workers are left to finish their runs. The coordinator's
4,920-second Modal timeout is that window plus 120 seconds to read and check
both outputs, aggregate them and record the outcome (see `worker_timeouts`).

If the coordinator itself fails after starting a worker, it fails the report
run with its own failure and leaves the started workers to finish.

Errors while reading or updating a simulation run never replace the failure
that caused them. If the coordinator cannot read or update the failed
worker's simulation run, it logs that error with the report run and
simulation run identifiers and the error type, but not the error's message,
and the report run still records the worker's failure.

Typed input failures, including invalid policy periods and SPM selection
errors, retain their code and bounded message through the segment, simulation,
and report layers. Unexpected exceptions are logged with their complete stack
trace and persisted as their redacted cause followed by the correlation ID,
for example `OperationalError in v2_economy_coordinator_claim: ...
(correlation_id=...)`. Redaction is described in the executor's
`run_execution.failure_causes` module; the cause is shortened, never the
correlation ID, to fit the 512-character summary. The coordinator and
simulation workers report each failure once, before any database write, and
that report carries the same correlation ID.

Before each v2 deployment, the independent API v2 precompute application
builds five annual US dataset files and 100 current-law baseline files: one for
each of 20 region groups in 2025, 2026, 2027, 2028 and 2029. Cache identities
include the bundle manifest digest, package and data versions, source-data digest, year,
region membership, scoping identity, output-plan digest, and the resolved SPM
selection the worker builds the simulation with. A baseline file has the name
.py's `Simulation.storage_id` gives the file it saves and loads: the identity's
simulation ID followed by the SPM selection's digest. Objects are
content-addressed and written with a create-only condition; an existing object
must have the expected digest and size. A stored file is never replaced, so
precompute computes only missing files and has no force option; the v1
`force_recompute` input does not reach it. To replace a bad file, delete it and
deploy again: the run recomputes it and repeats the determinism check.

Before publishing, precompute loads one stored baseline from the cache and
compares it with a fresh calculation. The check runs whenever a run computed
baselines, and also whenever no earlier run recorded a pass for the planned
baselines, so running again after a failed check repeats the check rather than
skipping it. A pass is recorded in the cache bucket, and the manifest is
published only when that record exists.

Precompute also builds per-state datasets, for each US state region whose
requests load a dataset other than the bundle default (the ACS-local dataset
since policyengine 6.7). It first makes sure the cache bucket holds one source
file per state of that dataset, at
`state-sources/1/us/<dataset SHA-256>/<STATE>.h5`. The first run on a new
dataset downloads it once and splits it by state, keeping each state's
households with the region's own row filter, the people in them and those
people's units. It refuses data in which a household's district code names
another state's district, because district runs read their state's file. Each
state's year file is then prepared from its own source file, in its own
container, for each precomputed year, and stored under the year file's own
name.

Precompute plans these files through the level handlers in
`prebuilt_cache/levels*.py`, which the run_simulation app also uses: the years
come from the US handler settings, the files from the handlers of the levels
`prebuilt_cache/cache_levels.py` lists for this cache (US national and state
year files, the state-group baselines, and each state's baseline on its state
year file). It publishes a canonical manifest containing the 105 national
files, the state datasets and the state baselines, each entry naming the
prebuilt folder its file lands in. The deployment passes that manifest's
SHA-256 digest, and the years and counts the cache must hold
(`expected_cache_contents`), into the US image build. The image build
downloads and verifies every listed file into its folder under the data
folder: the national year files and the baselines computed on them in
`prebuilt/us/<default dataset>/all/`, and each state dataset and its state's
baseline in `prebuilt/us/<dataset>/<state>/`. The deployed US worker reports
the cache's manifest digest, and release validation requires it to be the
digest the deployment built, as it does for the UK worker. The validation
record and the v2 version manifest hold no cache: their `cache` fields are
null. Entries written before 2028 and 2029 were added hold the US cache's
digest and its counts for three years (`PrebuiltCacheRelease`); released
readers accept only those counts, so later entries hold none. A state or
district calculation reads its state's file when the image holds it for the
requested year and .py would reuse it. Otherwise the worker downloads that
state's source file from the bucket its image names in
`US_STATE_SOURCE_BUCKET` and prepares the state's year file from it during the
calculation, at a state's size instead of the whole dataset's. A missing or
altered source file fails the calculation with an error naming the state, the
dataset and the path. Deployment validation requires the variable, and every
state's source file, with the worker's own credentials. The UK
and coordinator images do not contain these files. Deployment validation runs
one real 2026 region-group baseline and the first 2026 state baseline, and
requires each to load its precomputed file without recalculation.

Manifest schema version 2 records, for each country a worker application
serves, whether it is economy-capable (it has a single-simulation worker, so
its reports may be given to the report coordinator) and which function
calculates its households.

Readers released before a schema change reject fields they do not know, and the
manifest is published before the Cloud Run revision that reads it is promoted.
The publisher therefore writes the whole schema version 2 manifest under the
`active-schema-2-with-local-area-reports` key, the same manifest without the UK
entry's `local_area_reports` under the `active-schema-2` key (both described
below), and, in schema version 1 form (without the capability and household
fields), the same manifest under the `active-with-region-datasets` key, without
each country bundle's `region_datasets` under the `active-with-cache` key, and
without cache releases either under the `active` key; readers released before
each field keep reading the key that lacks it. A schema version 1 document
marks every listed country economy-capable, with no household function.

Readers released before `local_area_reports` use the `active-schema-2` document
while each older key holds its schema version 1 form; current readers use the
local-area report key's document in its place while `active-schema-2` holds its
copy, and otherwise follow the same rules. Schema version 1 cannot describe a
country that is not economy-capable, so a manifest holding one is written only
under the two schema version 2 keys (`active-schema-2` and
`active-schema-2-with-local-area-reports`) and the older keys keep the last
manifest written there; such a document is used unless the document under the
older keys was validated later. Otherwise readers use the
`active-with-region-datasets` copy only while it, with its region datasets
removed, equals the manifest under `active-with-cache`; otherwise they read
`active-with-cache`, falling back to `active` before the first publish that
writes it. Code released before schema version 2 or before region datasets
republishes only the older keys it knows, so after a rollback the out-of-date
copies stop matching and are no longer read, and the next publish starts from
what the older code wrote. That document has no household functions, so the
manifest names none for versions published before the rollback until each is
published again, and it lacks whatever only the schema version 2 keys held,
such as a version with a household-only country. Code released before cache
releases writes only `active`, which current readers do not read while
`active-with-cache` exists; a rollback that far needs the newer keys deleted
from the Modal Dict first. Removing the older copies needs a later change, once
no deployed or rollback revision reads them.

The UK entry's `local_area_reports` says that the worker's coordinator runs UK
local-area report runs, the runs of UK-wide and nation reports on the
local-area dataset, which calculate their full results and their constituency
and local-authority results, with withheld codes: the version of the runs it
accepts (`input_version`, `LOCAL_AREA_REPORTS_VERSION`) and the local-area
dataset (`dataset`). That dataset is the one the release routes constituency
and local-authority regions to, or null when it routes them to no dataset of
their own and a UK-wide or nation run on the national dataset calculates both
area levels itself. The publisher decides it by `uk_area_regions_routed` and
`routed_uk_area_dataset_name`, the rule the national aggregation's
`uk_area_breakdowns_omitted` and the UK worker use, so the simulation service,
which can't read the release kind from the catalog, can tell from it whether a
report on the local-area dataset is possible and which dataset it is.

The field is written only under the `active-schema-2-with-local-area-reports`
key, which current readers read first; `active-schema-2` holds the same
manifest without it, for readers released before it. An entry without it leaves
the field out, so its document and digest are as before. Readers use the new
key's document only while, without the field, it equals the `active-schema-2`
document and that document is current, and the publisher requires both keys.
Code released before the field republishes only the older keys, so after a
rollback the out-of-date copy stops matching and is no longer read; the next
publish starts from what the older code wrote, so versions published before the
rollback lose their `local_area_reports` until each is published again.
Deleting `active-schema-2` also stops readers using the new key, so the
region-dataset rollback step below sends every reader to `active-with-cache`.

The same window as for region datasets applies: a rollback deploys the older
coordinator before its publish job runs, so until then updated entry services
may start a local-area report run, whose simulations on the local-area dataset
the older UK worker refuses, failing only that run with its error recorded. To
avoid it, delete the `active-schema-2-with-local-area-reports` key from the
`simulation-api-v2-version-manifest` Modal Dict before deploying the older
code.

A rollback to code released before region datasets has one window: the older
worker is deployed before its publish job runs, and until that publish the
region dataset copy still matches, so updated entry services keep sending
regional provenance for state and district runs, which the older worker refuses.
Only API v2's state and district runs fail in that window, never API v1's
responses;
if the older deploy's validation fails, the window lasts until a later publish.
To avoid it, delete the `active-schema-2` and `active-with-region-datasets` keys
from the `simulation-api-v2-version-manifest` Modal Dict before deploying the
older code; readers released with `active-schema-2-with-local-area-reports`
then stop reading that key too.

`region_datasets` names the dataset each region type loads. The entry service
records that dataset as a state or district run's dataset provenance, and the
worker refuses a calculation whose provenance names another dataset than the one
it loads, except that it still accepts the default dataset from entry services
released before regional provenance. The bundle digest leaves `region_datasets`
out, so adding it did not change the digest of a running application.

Only an empty-policy baseline using the bundle's default dataset and an exact
region-group scope can read a baseline cache file. Reform calculations always
compute. Missing cache files fall back to calculation; a loaded file that does
not satisfy the requested output plan is recalculated. Each region-group log
records whether it loaded a complete file, recalculated an incomplete file, or
computed because no file existed.

## v2 household functions

The versioned v2 application also defines a household function for each
country, `calculate_household_us` and `calculate_household_uk`. A household
calculation is one household, in the Public API's situation shape and with
optional axes, for one year under one policy, as a household job or a
household simulation run is one household, one year and one policy. A call
for a household job, or for deployment validation, makes one calculation:
it takes a `HouseholdExecutionRequest`
and returns a `HouseholdExecutionResult`, which holds the calculated
household with its warnings and SPM receipt, or a typed
`HouseholdExecutionFailure`, from
`policyengine_simulation_contract.household_execution`, as JSON. The request
names the run's year, such as a stored household's default year. A
calculate-full request adds the household's missing variables for that year,
and an axis or a variable value given without a period is for that year too;
every other value is calculated for the period the household names.
The Public API instead takes the year for added variables from a person named
`you`, or the current year (v2 households name people by record ID), and
leaves values and axes without a period to the country model's own default
year. Otherwise the
calculation follows the Public API's household calculation, including its
input errors, warnings and SPM receipt. A function refuses a request for
another country, and returns a `bundle_mismatch` failure for a request that
names another bundle. The Simulation Entrypoint calls them for
`/household-calculations` and for household reports on `/reports`.

Each household function is a method of a Modal class of its own country,
`HouseholdWorkerUS.calculate_household_us` and
`HouseholdWorkerUK.calculate_household_uk`, whose containers start from a
memory snapshot. Before the snapshot, the class's hook loads the country's
household model and, in the container Modal snapshots, calculates the
deployment validation's household under current law, with no telemetry and
no Secret (`src/modal/v2_household_snapshot.py`). The method keeps the
function's name, which the v2 version manifest's `household_callable`
stores, and the contract's `household_worker_class_name` names its class.
The Simulation Entrypoint and deployment validation call only the method:
the application defines no plain function of that name, and an application
deployed before the classes, which has only the plain function, can't serve
household calculations.
Each call records how its container started and its number in that
container (`container_start` and `container_call_number`).

A call can name a household job, a `household_jobs` row the Simulation
Entrypoint inserts pending, with the `household_job_id` keyword argument. As
the Modal worker role, the function then claims the job under its own Modal
call ID, while the job is pending or running and records no call or this
call, and records the outcome on it: a `HouseholdExecutionResult` as the
job's `result`, with status `succeeded`, or a `HouseholdExecutionFailure` as
its `result`, with status `failed` and a one-line summary (the error code and
message, at most 500 characters) as its `error_message`. A job another call
holds, or one already finished, returns `deduplicated`, the job's ID and its
status, without calculating. An error outside the calculation, or Modal's
cancellation of the call, fails the job with a summary naming only the
error's type and no `result`, then propagates; a pre-emption records nothing,
because Modal runs the call again under the same call ID. Each write sets
only columns the role may update: `status`, `modal_call_id`,
`error_message`, `result`, `started_at`, `completed_at` and `updated_at`. A
call that names no job, as deployment validation makes, touches no database.

A call can instead name a household report run, with the
`household_report_run_id` keyword argument, and then takes a
`HouseholdReportRunCalculation`
(`policyengine_simulation_contract.household_report_execution`): the
baseline's `HouseholdExecutionRequest` and, optionally, the reform's, each
request's calculation ID naming its simulation run. A call names at most
one of a job, a report run and an extra calculation. The function then:

1. claims the report run under its own Modal call ID, as a report run's
   coordinator does, and reads which baseline and reform simulation runs it
   names;
2. validates the payload and checks that its runs are those;
3. for each side, claims the side's simulation run, calculates it with the
   variables its run records in `household_run_variables` (every variable
   without a row, whatever the payload lists, since identical requests
   share runs), and writes its `HouseholdExecutionResult`, or its `HouseholdExecutionFailure`
   and one-line summary, to the run's `household_result` and
   `error_message`;
4. marks the report run succeeded only if every side's run did, or fails it
   with the first such side's reason.

Both sides are always calculated, so each run has its own outcome. A report
run another call holds, or one already finished, returns `deduplicated`, the
report run's ID and its status, without calculating. A restarted call keeps a
side it already recorded.

Identical household requests share simulation runs (C1 · 24, answer 8), so,
as a report run's coordinator does, the function waits for a side whose run
another call holds, once the sides it can claim are done: it uses the run once
it succeeds, takes its recorded failure as the side's, claims and calculates
it here if it is left pending with no call, and fails it, while it still
records that call, only once Modal reports the call ended without an outcome
(`modal_call_ended`). The holding call is another household function,
which goes on to its other side and its own waits once it has recorded the
run, so the wait reads the run before each probe and takes a finished run at
once. A side still held
`HOUSEHOLD_SIDE_WAIT_SECONDS` (780) after the call's start, inside the
function's 900-second Modal timeout, fails the report run and is left to its
call; a waiting call holds one of the household functions' containers. A run
named on both sides, as a report comparing a policy with itself names one, is
calculated once and is both sides' outcome. An error, a refused payload
included, or Modal's cancellation fails the report run and each simulation run
this call holds, with a summary naming only the error's type, then propagates;
a run it never claimed, which other report runs may share, is left as it is. A
pre-emption records nothing. An error in the report run's claim, or in the
read of its simulation runs, fails the report run if the claim applied
before the error, and leaves its simulation runs to the stuck-run sweep.

A household report's re-run (`POST /reports/{report_id}/runs`) joins or
creates its report run as an economy report's does, each side's run of its
own household simulation on the request's catalog version, in the report's
year. The service starts one call for a run it created, as for a new
household report, and the function claims and calculates it as it would a
new report's run.

A call can instead name an extra calculation of a household report run's
simulation run, with the `household_run_calculation_id` keyword argument,
and then takes that calculation's `HouseholdExecutionRequest`, whose
calculation ID is the calculation's. The service inserts the
`household_run_calculations` row pending, starts the call, and records its
ID (`POST /reports/{report_id}/runs/{report_run_id}/household-calculations`).
The function claims the row under its own Modal call ID, calculates the
request, and records the `HouseholdExecutionResult` as its `result`, or the
failure's one-line summary as its `error_message`, as for a household job: a
row another call holds, or one already finished, returns `deduplicated`, the
calculation's ID and its status, without calculating; any other error or
Modal's cancellation fails it with a summary naming only the error's type;
a pre-emption records nothing.

API v1's revision that adds `household_run_variables` and
`household_run_calculations` must be applied in an environment before this
release deploys there: the service's `/ready` privilege check names both,
every household report side reads `household_run_variables`, and the
stuck-run sweep lists `household_run_calculations` on every pass. Between the
promotion of the Simulation Entrypoint and the move of the v2 default, the
entry may start the previous default's household function with the new
keyword, which that function does not take: the call fails before any claim
and the stuck-run sweep fails the row once it is ten minutes old. Nothing calls the
route until API v1 does.

The stuck-run sweep (`src/modal/run_sweep_app.py`) fails household jobs
nothing will finish by the rule it applies to report runs and simulation
runs (a household report run and its simulation runs are judged as any
report run and its simulation runs are), counting a job's age from its
creation: a pending job with no call
recorded ten minutes after its creation, a pending or running job once
Modal reports its recorded call ended, and any job still unfinished 24 hours
after its creation, whatever Modal reports. It judges simulation runs' cliff
results, then household runs' extra calculations, last, by the same rule,
counting from a row's first claim or, while it is pending, its creation.

- Image: the CA store, the frozen `modal-simulation-image` dependency group
  and the source packages, without the bundle's datasets or the API v2
  cache. Building it needs no secret.
- Secrets: only `policyengine-modal-worker-database`, whose
  `MODAL_WORKER_DATABASE_URL` connects as the Modal worker role, to record
  the household job or household report run a call names. Like the coordinator and the simulation
  workers, the application cannot deploy to a Modal environment without it.
  A household calculation reads no private data or Cloud Storage. Telemetry
  authenticates with the identity token Modal gives every container
  (`MODAL_IDENTITY_TOKEN`) and the workload identity settings baked into the
  image at deployment.
- Limits: 2 CPUs, 4,096 MiB of reserved and 16,384 MiB of maximum memory, a
  900-second timeout, no retries, and a Modal `max_containers` value of 20,
  for each class.
- A class's container starts with its country's model loaded, from the
  memory snapshot.

Deployment validation calls each household class's method with a one-adult,
current-law household and requires a successful calculation with the deployed
bundle, reported under the household function's name, with a number for the
household's net income. The validation record keeps each invocation ID, and the manifest
publisher records a country's `household_callable` only when the record shows
its function was validated. A failed household validation fails v2 worker
validation like any other validation failure: the manifest is not published,
and, as described under "Release and deployment constraints", the deployment
does not promote the new Simulation Entrypoint revision.

## Retention

The artifact bucket deletes private API v2 objects after 30 days. The
simulation output bucket deletes nothing (see "Where output files are kept").
This application registers no periodic cleanup function.
