# policyengine-simulation-executor

PolicyEngine Simulation API service.

## Modal image dependencies

The executor images (`src/modal/app.py` and `src/modal/v2_app.py`) install
their runtime packages straight from this project's `uv.lock` via
`uv_sync(frozen=True, --only-group modal-simulation-image)`. Image
packages therefore match the versions the test environment runs against
and can only change through a relock — never through a fresh resolution
at image-build time (issue #602 is what happens otherwise).
Both the executor project and `modal-simulation-image` declare
`policyengine[models]` at an exact wrapper version. That extra declares the
wrapper's exact core, country-model, and SPM calculator dependencies, and
`uv.lock` records the versions that uv resolved. Neither dependency list
duplicates those component versions.

After `uv_sync`, `policyengine bundle install --no-packages` downloads and
verifies the certified datasets and writes the bundle receipt. It does not run
pip or alter the locked Python environment. The v1 worker, API v2 workers,
precompute, and import-smoke paths share this package and data arrangement.
The gateway lives in its own project and installs from its own lock; see its
README.

To change a PolicyEngine release, update the `policyengine[models]` requirement
in the project dependencies and `modal-simulation-image`, then run `uv lock`.
The automated updater changes only those wrapper requirements; it reads the
wrapper's release manifest to verify and report the selected component and data
versions. Other image dependencies belong in `modal-simulation-image`. PRs
touching image inputs run in-image import smokes through
`.github/workflows/pr-image-smoke.yml`: `src/modal/smoke_app.py` for the v1
worker image, and `src/modal/v2_image_smoke.py` for every v2 image (the report
coordinator, the country simulation workers, the US one without its API v2
cache layer, and the household functions, where it also calculates a
household). Note that any change to the
group or lock invalidates the image layer cache, including the artifact
fetch layer below.

## Routing publication and rollback

Routing writes run only through `simulation-deploy.yml` or
`simulation-rollback.yml` in `PolicyEngine/policyengine-sim-api`. These
workflows share the repository-wide `simulation-deploy-main` concurrency group
with `cancel-in-progress: false`, which serializes publication and restoration.
The routing CLI and library check the GitHub Actions repository and caller workflow
before writing. Run the deployment or rollback workflow to change routing; local
read-only queries, `--dry-run`, `--plan-out`, and `--plan-latest-out` remain
available.

Before changing live routing, each publication keeps its plan as an artifact,
including a unique publication ID and the complete state it replaces. Recovery
and deployment-run rollback restore that state only while the corresponding
publication is still active. Manual rollback checks the plan inventory across
all run attempts before restoring the chain. A version-mode rollback instead
moves latest to an already published version and keeps other versions pinnable.
The gateway runs comparison requests only on apps that define the
`SimulationWorker` class (policyengine.py 6.20.0 and later). A restore that
would move latest to another app that Modal finds without that class is
therefore refused, and routing is left unchanged. The one exception is
undoing the pending publication's own plan, which always puts back what it
replaced, because every other routing change refuses while a publication is
pending. That covers recovery and a deployment's restore of its own
unfinished publication after a failed step. It can put latest back on an
app from before policyengine.py 6.20.0, if latest was on one before that
deployment.
Routing writes and recovery use no lease or lock expiry wait.
For a same-version redeploy that replaced a Modal app in place, redeploy the
previous commit to recover its code; restoring routing alone cannot recover it.

A deployment publishes routing twice (rule `sim.deploy.latest-moves-after-checks`):

1. **Before its checks**, `update_routing` adds the release's routes (its
   policyengine.py version and its US and UK model versions, mapped to the
   deployed app) and its bundle manifest, and leaves `latest` alone. The
   checks pin those versions, so they reach the release through the gateway,
   while unpinned requests still reach the previous release. Requests that
   pin one of the release's US or UK model versions without a policyengine.py
   version reach the release from this point, including a model version it
   shares with the previous release. The job completes its own publication,
   so a failed check leaves the routes in place, and those requests keep
   reaching the failed release until a rerun succeeds or a rollback with
   `deploy_run_id` removes its routes.

   The job publishes only into a stored routing state that is already valid
   with a complete `latest` (a routed policyengine.py, US and UK version), or
   into a missing or empty one: the first publication, which makes the
   release latest (if the gateway was resolving through the legacy version
   Dicts, those requests move to the release at this step). Before
   publishing anything, it refuses any other stored state, which an operator
   must repair, and refuses to reroute `latest`'s policyengine.py version to
   the release when that version's stored route names another app.
2. **After every check and the Cloud Run promotion**, `publish_latest` moves
   `latest` to the release when it is newer (or with `force_latest`), checks
   with the entrypoint smoke that the release is routed and, when it is now
   latest, that unpinned requests reach it, and completes its publication. If
   a step after recording fails, it restores the state it replaced; the Cloud
   Run promotion, which ran before it, stays. It journals a new state even
   when `latest` stays, so each attempt that reaches it replaces an earlier
   attempt's outcome.

No job that runs after `update_routing` is upstream of it, so "Re-run failed
jobs" after a failed check reruns the failed checks, `publish_latest` and the
finalizer without republishing the routes.

Before uploading each plan, its job records the full plan as a pending
publication in the routing store. The always-running `finalize_routing` job reads
that journal after every release check and `publish_latest`, and resolves a
publication that a failed or cancelled job left pending: if all checks pass and
live routing matches the planned state, it marks the publication completed;
otherwise it restores the recorded previous state and marks it restored. When
nothing is pending it reports the outcome this run last recorded. Finalization
uses the deployment run ID and release environment, so failed-job reruns can
finish an earlier attempt. Artifact upload failure does not prevent recovery.
`deployment_ready` requires `publish_latest` to succeed and a successful
finalizer with outcome `completed` before reporting the release green.

Until completion or restoration, new routing writes refuse to proceed. If the
finalizer's runner is lost, run `simulation-rollback.yml` with `target=beta` or
`target=prod` and `resolve_pending_publication=true`. Leave `deploy_run_id`,
`policyengine_version`, `expected_latest`, and `entrypoint_revision` blank. This
serialized recovery prints the pending plan and invokes the same finalizer with
failed gates against the target's journal, restoring even a plan that was never
applied or uploaded. It only resolves Modal routing; inspect Cloud Run traffic
separately after an interrupted promotion. If live routing is neither the plan's
previous nor planned state, recovery fails and leaves the record pending for an
operator to investigate. A finalizer for another deployment run cannot modify it.

For a completed release, use `deploy_run_id=<original GitHub run ID>` with `target`
to restore its saved artifact plans (each attempt's routes plan,
`routing-plan-<target>-<attempt>`, and latest plan,
`routing-latest-plan-<target>-<attempt>`), or
`policyengine_version=<published version>` to move latest to that release.
GitHub stops listing an attempt's artifact once the job that uploaded it
reruns; the restore accepts such a missing plan only when the plans published
before and after it show its change undone, and otherwise refuses rather than
stopping short. Leave `resolve_pending_publication=false` in both
modes. Both sign in to Google Cloud and read the stable Cloud Run service
before they change routing; the simulation entrypoint's `DEPLOYMENT.md` says
when that stops them. Read-only
`--print-pending-plan --environment staging|main` also displays the durable plan
without changing routing.

## v2 default version

API v2 keeps its own manifest of deployed v2 workers, in the separate
`simulation-api-v2-version-manifest` Modal Dict, and the Simulation Entrypoint
resolves each API v2 report through the manifest's `default_version`. A
deployment that publishes API v2
changes the manifest twice (rule `sim.deploy.v2-default-moves-after-checks`),
with its own mechanism, separate from the v1 routing jobs above:

1. **Before its checks**, `publish_v2_manifest` adds the release's
   worker with `update_v2_version_manifest --keep-default`, leaving the
   default version as it is. It refuses a manifest that is missing (see
   below). API v2
   reports keep reaching the previous worker. No check that runs after this
   publication is upstream of this job, so "Re-run failed jobs" after a failed
   check or default move never republishes the worker.
2. **After every check and the Cloud Run promotion**,
   `publish_v2_default` moves the default to the release's worker
   when it is newer (`--move-default`), keeping a plan of the manifest before
   and after; checks, from the runner, that every key holds what it wrote and
   that a `V2ManifestLoader` (the reader the entrypoint uses) resolves the
   plan's default (`--verify-plan`); and, if a later step
   fails or the run is cancelled, writes back the manifest it replaced, only
   while the stored manifest is still what it wrote (`--restore-plan`).
   In a deployment from `main`, the same job then deploys the unversioned
   stuck-run sweep (`src/modal/run_sweep_app.py`), which fails the report
   runs, simulation runs, household jobs, simulation runs' cliff results and
   household runs' extra calculations nothing will finish, and whose
   schedule starts as soon as it deploys; a failed sweep deploy, including a failed build of its
   image, fails the job and so puts the previous default back. It then runs
   the sweep application's `delete_replaced_inline_household_jobs` once with
   `modal run`: it deletes each finished job of a household given in the
   request (a `household_jobs` row with no `household_id`) whose country and
   versions are not those of a household function in the default's app or in
   the app of the version before it, read from the environment's v2 version
   manifest, once the job finished more than ten minutes earlier. Pending and running jobs, and those that
   finished in the last ten minutes, stay, so a caller still reading a job
   finds its result; a later deployment deletes them. A failed deletion also puts the
   previous default back. A deployment from another branch leaves the sweep,
   and the jobs, as they are.
   `deployment_ready` requires this job to succeed whenever API v2 was
   requested. This job does not wait for the v1 `publish_latest` job, so the
   API v2 default can move even when v1 `latest` does not; `deployment_ready`
   then fails the deployment.

The v2 worker's Modal app is named after the policyengine.py version alone, so
a deployment that does not change that version redeploys the current worker's
app in place, before the checks; the ordering above applies to a deployment
that changes it.

The manifest is three keys, one copy for each generation of reader, written
one after another, so a write that stops part-way leaves some keys on the
previous manifest. The move refuses to start unless all three hold the same
manifest, the check reads all three, and the restore recognises a part-way
write of either the move or an earlier restore and writes the starting
manifest back to every key. Modal expires a Dict entry after 7 days without a
read or write, and current readers read the oldest key only when neither newer
key exists, so it can expire between deployments. A write never deletes a key,
so the move, check and restore accept a missing older key; a move or restore
that writes the manifest writes it again, and otherwise the next deployment's
worker publication does. The newest key is required. A move that leaves the
default where it is writes nothing, so the manifest's digest, which API v2
report identities include, stays the same. A release with a newer worker
changes the digest twice, at the worker publication and at the move, so API
v2 reports created between the two get identities with the intermediate
digest.

The entrypoint reads the manifest only when a request needs an API v2 worker,
and beta can go a week without one, so without other reads a week with no
deployment would let all three keys expire. The scheduled workflow
`v2-manifest-refresh.yml`
(rule `sim.deploy.v2-manifest-read-daily`) reads every key once a day in
each Modal environment a deployment publishes the manifest to (`staging` and
`main`), with `update_v2_version_manifest --refresh`, and fails when there is
no manifest. GitHub notifies only whoever last changed a scheduled workflow's
schedule of a failed run, and disables schedules in a public repository after
60 days without activity; either way, a deployment then refuses the missing
manifest as described next.

A missing manifest, never published or expired, looks the same to a
deployment, and publishing into it would make the release's worker the default
before the checks and leave out every earlier worker. So the deployment's
worker publication refuses it, before the checks, and opens the Dict without
creating it. The integration tests need that publication, so the refusal holds
up the whole beta deployment, and prod after it, until the manifest is
recovered. To recover, an operator, with Modal credentials for the workspace
(their own token; the deployment uses the repository secrets `MODAL_TOKEN_ID`
and `MODAL_TOKEN_SECRET`), from `projects/policyengine-simulation-executor`,
while no deployment is running:

1. Confirms the manifest is missing: `uv run --frozen python -m
   src.modal.utils.update_v2_version_manifest --environment <modal environment>
   --refresh` reports "there is no v2 manifest", as it also does when the Dict
   itself does not exist. Any other error is not a missing manifest.
2. Starts the manifest with the worker that was API v2's default before the
   failed deployment, so that the failed deployment's own default move still
   waits for its checks. That worker is the `default_version` of the `after`
   manifest in the newest `v2-default-plan-<release environment>-<attempt>`
   artifact, or of its `before` manifest if that run's restore step reported
   "restored" (kept 30 days; past that, the last deployment whose "Move the
   v2 default to the release after every check" job succeeded). The
   worker's `validation.validation_invocation_id` and `validated_at` in that
   manifest identify the deployment that published it, where several kept
   the same policyengine.py version. Use
   the release environment that deploys to the Modal environment being
   recovered: `beta` for `staging`, `prod` for `main`. From the commit of the
   deployment that published that worker, after `uv sync --frozen`, with that
   deployment's `v2-worker-validation-<release environment>` artifact, run
   `uv run --frozen python -m src.modal.utils.update_v2_version_manifest
   --environment <modal environment> --validation-file <validation.json>
   --first-publication`; on a commit from before `--first-publication`
   existed, leave that option out, which starts a missing manifest the same
   way but does not refuse an existing one. If the failed deployment keeps
   that policyengine.py version, its worker app has already replaced that one
   in place, so use the failed deployment's commit and artifact instead. In a
   new Modal environment there is no earlier worker, and the failed
   deployment's own worker starts the manifest. `--first-publication` refuses
   a manifest that exists.
   In this step and the next, a deployment from before the artifacts took
   these names kept each under an older name that ends the same way, so look
   for the artifact whose name ends in
   `v2-default-plan-<release environment>-<attempt>` (kept 30 days) or in
   `worker-validation-<release environment>` (kept for the repository's
   default of 90 days).
3. Publishes the worker of the version API v1 is deployed with, unless step 2
   did: the same command, from the commit and artifact of the last deployment
   that published that worker, with `--keep-default` in place of
   `--first-publication`. Several deployments can keep one policyengine.py
   version, each replacing its app in place, and the entry has to describe the
   app that runs now. Until then every request naming that version answers
   400 `unknown_policyengine_version`. This comes before step 4 because a
   deployment writes the same manifest, and its last jobs stop the household
   containers, and delete the finished inline jobs, of a version the manifest
   doesn't name.
4. Reruns the failed jobs.

Other earlier workers' entries are not restored, so a request that names one of
them fails until it is published again.

The plan is kept as the `v2-default-plan-<environment>-<attempt>`
artifact whenever the move step ran, including a move that stopped part-way;
`<environment>` is the GitHub release environment, and `beta` deploys to the
Modal environment `staging`, `prod` to `main`. The move step adds the
manifest's digests before and after the move, and whether requests that pin no
v2 version now reach the release's worker, to the run's summary page.
If the restore step itself fails, an operator downloads that attempt's artifact
and, from `projects/policyengine-simulation-executor`, runs
`uv run --frozen python -m src.modal.utils.update_v2_version_manifest
--environment <modal environment> --restore-plan <plan.json>` with Modal
credentials for the workspace (the deployment uses the repository secrets
`MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`). Do this before rerunning the job or
deploying again. A rerun's move refuses keys that hold different manifests, and
its own restore has no plan from the earlier attempt. The next deployment's
worker publication reads the manifest the way a reader does and rewrites every
key from that copy. After a move that wrote only the newest key, that drops
the region datasets of every worker already in the manifest; after one that
wrote the two newest, the failed release stays the default until that
deployment's own move. No workflow
restores an earlier default after a completed deploy, and the deployment's
`force_latest` input does not move the v2 default. Only an operator's
publication (`--first-publication`, or `--validation-file` alone) creates the
manifest Dict, so a deployment's publication, a move, check, restore or refresh
against a Modal environment without one fails instead of creating an empty Dict
there.

If the runner is lost after the move starts writing and before the plan is
uploaded, no plan is kept and no restore runs. The default then stays on the
release, which passed every check, and the deployment fails. "Re-run failed
jobs" finds the default already on the release, writes nothing and succeeds,
unless the write stopped part-way: then the rerun's move refuses the keys, and
an operator repairs them by hand.

### Simulation worker snapshots at each deployment

Modal takes a worker class's memory snapshot only when it starts a container
of the class, and a snapshot serves only containers on the same machine type.
So right after the release validation, the `deploy_v2_workers` job's step
"Take the worker classes' memory snapshots" runs
`src/modal/utils/take_v2_worker_snapshots.py` (through
`.github/scripts/take-v2-worker-snapshots.sh`) against the app the
deployment just deployed. It calls `describe_container_start` six times on
each of `SimulationWorkerUS`, `SimulationWorkerUK`,
`SimulationSegmentWorkerUS` and `SimulationSegmentWorkerUK`, all 24 calls at
once. The method calculates
nothing: it holds its container for 300 seconds, so the other calls of its
class need containers of their own, then answers the container's
`MODAL_TASK_ID`, how it started (`took_snapshot`, `restored_from_snapshot` or
`no_snapshot`, as the `container_start` attribute reports it) and its .py
version. It writes no record and takes no container call number.

The step prints each answer, and fails the deployment when a call fails,
doesn't answer within 3,600 seconds (the classes' shortest time limit, the
part workers', which Modal also applies to a container's start), answers in
another form or names a .py version other than the bundle's. Since each call
holds its container for 300 seconds, a container has to start within 3,300
seconds for its call to answer in time. A `no_snapshot` answer, or fewer than six containers answering a
class, prints a GitHub warning and doesn't fail it. Every deployment runs it.
A container placed later on
another machine type still takes a snapshot of its own. The 24 calls' 300-second holds
cost about $0.76 a deployment at Modal's list price, an estimate that leaves
out the time each container takes to start and its idle time before Modal
stops it.

### Household containers

The v2 app calculates households in the methods `calculate_household_us` and
`calculate_household_uk` of the Modal classes `HouseholdWorkerUS` and
`HouseholdWorkerUK`. Their containers start from a memory snapshot taken
after the classes' snapshot hook loaded the country's household model and,
in the container Modal snapshots, calculated the release validation's
household under current law (`src/modal/v2_household_snapshot.py`), so a new
container no longer loads the model in its first call. The app defines no
plain functions of those names: the simulation service and the release
validation reach the calculations only through the classes.

The classes take their minimum container count and idle window from the
deploy, which passes the reusable deploy workflow's
`household_function_min_containers` and
`household_function_scaledown_window_seconds` inputs to `modal deploy` as
`HOUSEHOLD_FUNCTION_MIN_CONTAINERS` and
`HOUSEHOLD_FUNCTION_SCALEDOWN_WINDOW_SECONDS`
(`src/modal/v2_household_scaling.py`). Production keeps one container per
class running, so a household calculation after a quiet period doesn't wait
for a container to start, and stops extra containers after 600 idle seconds;
staging keeps none, with Modal's 60 seconds. Without the variables, the
classes keep none and use Modal's idle window; an invalid value stops the
deploy. At list price, a 2-core, 4 GiB container running all month costs about
$92. Apps deployed before the classes gave these settings to their household
functions.

An app deployed before the classes has only plain household functions, so
it can't serve household calculations, and neither can a simulation service
revision deployed before the classes, which calls only those functions. Any
step that leaves the manifest's default on an app deployed from a commit
before the classes stops household calculations, for example:

- someone moves the manifest's default back to such an app by hand;
- "Re-run failed jobs" on a deployment from before the classes moves the
  default to that deployment's app again;
- the default's own policyengine.py version is deployed again from a commit
  before the classes (a rerun of that deployment's `deploy_v2_workers` job,
  or a deploy started from that commit), which replaces the default's app in
  place with one that has no classes;
- a deploy started from a commit before the classes, such as an older branch
  dispatched to staging, whose policyengine.py version is newer than the
  default's, moves the default to its own app.

Every policyengine.py version's v2 app stays deployed, and the simulation
service calls the household classes of the version a request names: the one
API v1 is deployed with. After a newer version deploys, that is the version
before the default until API v1 is upgraded, and then the default. So after
`publish_v2_default` succeeds, the job
`lower_replaced_household_containers` runs
`src/modal/utils/lower_replaced_household_containers.py`, which changes only
minimums, through Modal's `Obj.update_autoscaler` for a class and
`Function.autoscaler.update` for a function:

1. It reads the default from the manifest and lists the Modal environment's
   apps with `modal app list --json`. If the list doesn't show the default's
   app as deployed, it can't be trusted, and nothing changes.
2. It sets the default's household classes to the environment's minimum,
   the same input the v2 deploy step uses. An earlier run may have set them
   to 0 while the app wasn't the default, and "Re-run failed jobs" on an
   older deployment can make that app the default again without deploying
   it. For a class the default doesn't define, as in an app deployed before
   the classes, it sets the household function of the method's name instead:
   the job only changes container minimums and never runs a calculation, so
   it still reaches such an app's plain functions by name.
3. It leaves the app of the version before the default as it is: the newest
   version in the manifest that is older than the default. API v1 is
   normally on that version until it is upgraded, so the deployment changes
   nothing for it.
4. It sets the minimum to 0 on the household classes and functions of every
   other deployed v2 worker app, including one whose deploy failed before the
   manifest named it.

So in production two versions' apps keep containers running, four in all. (The
job never raises the minimum of the version before the default, so an app an
earlier deployment set to 0 stays there.) The job doesn't know which version API v1 is on. That version isn't one of the two
when:

- API v1 is more than one version behind the default;
- a version between the two was published but never became the default, as
  when its deployment failed its checks: that one counts as the version
  before the default, and keeps its containers;
- an operator moved the default below API v1's version; or
- an operator started the manifest again without API v1's version.

In the first three, API v1's calculations still run on its own version, but
can wait for a container to start, and each deployment from `main` deletes its
jobs of households given in the request that finished more than ten minutes
earlier. This lasts until API v1's version is one of the two again, normally
because API v1 is upgraded. In the last, its requests are refused until its
version is published.

It leaves the idle window, the container limit and every other app as they
are. A failed update, a default with neither a household class nor its
function, or a minimum Modal reports other than the one requested fails the
job, after every other class and function has been tried, and so the
deployment; the default stays where it moved. A later `modal deploy` of an app
gives its classes and functions the deploy's minimums again.

Four cases leave the minimums wrong until the next deployment whose default
job succeeds, or until someone runs the script by hand (below):

- **A deployment that fails after deploying its v2 app**, before or during
  the default move, keeps that app's household containers, because the job
  runs only after a successful move. If its worker was published, the next
  newer version's deployment keeps them too, as the version before the
  default (above); the one after that lowers them.
- **A run cancelled after the default moved, or a failed run of this job**,
  leaves replaced apps' household containers running, and possibly the new
  default's classes at 0.
- **A default an operator moves by hand**, with `--restore-plan` or a
  publication, keeps the minimums the last run gave: 0 on the new default's
  household classes (or, in an app from before the classes, its functions)
  unless it was the version before the default, and the deploy's minimum on
  the app it replaced.
- **"Re-run failed jobs" on a deployment from before the household
  classes** runs that commit's script, which changes only household
  functions. An app with the classes that it doesn't make the default keeps
  the deploy's minimum on its classes: one container each in production. If
  the default has the classes, that script leaves them as an earlier run
  left them, possibly at 0, so calls wait for a restored container. It also
  sets the default's plain household functions to the minimum: a default
  deployed after the plain functions were removed has none, so that update
  fails, and the job with it.

To run it by hand, with Modal credentials for the workspace, from
`projects/policyengine-simulation-executor`, run
`uv run --frozen python -m src.modal.utils.lower_replaced_household_containers
--environment <modal environment> --manifest-name
simulation-api-v2-version-manifest --default-min-containers <n>`, with the
environment's minimum: 1 for `main`, 0 for `staging`.

## Baseline artifact pipeline (precompute → store → image fetch)

The precompute app fills a content-addressed GCS store for one country
(`--country`, default `us`), planned by that country's level handlers
(`src/policyengine_simulation_executor/prebuilt_cache/levels*.py`). For the
US it builds the default dataset's year file for 2026, 2027, 2025, 2028 and
2029, the current-law baseline of each of the 20 groups of states per year
(100 in all), state
year files: for each state region whose requests load a dataset other than
the bundle default (the ACS-local dataset since policyengine 6.7), one file
per state and year, prepared from that state's households alone, and each
such state's current-law baseline on its own year file.
Before it builds any state year file, the US precompute makes sure the bucket
holds one source file per state of that dataset, at
`state-sources/1/us/<dataset SHA-256>/<STATE>.h5`. The first run on a new
dataset downloads it once, checks its SHA-256 and splits it by state; it stops
if a household's district code names another state's district, or if a state
has no households. Later runs find the files and split nothing. The path names
no .py version, so a release that keeps the dataset keeps the files. Each state
year file is prepared in its own container, with the memory a worker has.
For the UK it builds two whole-dataset year files for 2026, 2027, 2028 and
2029, the same way as the US national year file, and each year's UK-wide
current-law baseline on the default dataset's year file, and each year's
UK-wide local-area breakdown baseline on the dense dataset's year file.
UK-wide, group-of-nations and nation runs read the default dataset's year
file, and UK-wide runs load the baseline under the fixed ID they already get.
Local-area breakdowns and single constituency and local-authority runs read
the dense dataset's year file (the dataset the bundle routes constituency and
local-authority regions to), and UK-wide local-area breakdowns load their
baseline under a fixed ID keyed to that year file. The image holds no copy of
the dense source file; the precompute downloads it before writing each dense
year file. The deploy copies the files into the image, and the runtime loads
them instead of computing them. Library logic
lives in `src/policyengine_simulation_executor/precompute.py` (keys:
`artifact_keys.py`, store client: `artifact_store.py`); the Modal app
(`src/modal/precompute_app.py`) is plumbing only.

The deploy pipeline runs it automatically: two steps of the reusable deploy
workflow's executor job fill the store on both legs before each deploy, the
US first and then the UK (via `.github/scripts/modal-precompute.sh
<environment> <force> <country>`, bucket from the repo-level
`POLICYENGINE_ARTIFACT_BUCKET` Actions variable), and the deploy
workflow's `force_recompute` dispatch input threads through as `--force`
to both. Manual runs remain valid for ad-hoc warming:

    export POLICYENGINE_ARTIFACT_BUCKET=<bucket-name>
    uv run modal run --env=staging src/modal/precompute_app.py
    uv run modal run --env=staging src/modal/precompute_app.py --country uk

The deploy step consumes both precompute steps' manifest digests
(`POLICYENGINE_MANIFEST_DIGEST` for the US, `POLICYENGINE_UK_MANIFEST_DIGEST`
for the UK): `src/modal/app.py` resolves each manifest from GCS on the
deploying machine and passes its content as a `fetch_artifacts` image
layer's args (`src/modal/_image_setup.py`), one layer per country, the US
first. Each layer downloads its country's full file set under
`POLICYENGINE_DATA_FOLDER`, each file in
`prebuilt/<country>/<dataset>/<state code or all>/` under its own name: for
the US, about 720 MB of national year files and group-of-states baselines in
`prebuilt/us/<default dataset>/all/`, plus several GB of state year files and
state baselines in `prebuilt/us/<state-level dataset>/<state>/`; for the UK,
the national year files and UK-wide baselines in
`prebuilt/uk/<default dataset>/all/` and the dense year files and UK-wide
breakdown baselines in `prebuilt/uk/<dense dataset>/all/`. The layers
sit between the version env and the source mount — do not reorder. Because
the manifest is
content-addressed and rides in the layer args, Modal's layer cache rebuilds
the layer exactly when the file set changes and never otherwise; there is no
forced rebuild to run. The layer refuses a manifest of another schema or one
computed for package versions other than the image's own, checks each
downloaded file's SHA-256 and size against the manifest, refuses a file
already in the image, and fails the build on any missing store object.

After the health check, each deploy leg writes a
`deployed/<environment>.json` marker (`deployed/beta.json`,
`deployed/prod.json`) recording the US and UK manifest digests
(`manifest_digest`, `uk_manifest_digest`), versions, and run identity — the liveness signal for artifact garbage collection.
No manifest names the state source files under `state-sources/`. Anything
that deletes old objects from a bucket has to keep the ones of every dataset
a deployed release uses: a state or district run in a year without a prebuilt
file fails without its state's.

Local `modal deploy` runs need the same inputs the CI deploy job has:

    export POLICYENGINE_ARTIFACT_BUCKET=<bucket-name>
    export POLICYENGINE_MANIFEST_DIGEST=<from a US precompute run's MANIFEST_DIGEST= line>
    export POLICYENGINE_UK_MANIFEST_DIGEST=<from a UK precompute run's MANIFEST_DIGEST= line>
    # plus GCP credentials (GCP_CREDENTIALS_JSON, or gcloud ADC)

Without either digest the deploy fails at that country's fetch layer, by
design: a digest-less deploy can never silently ship an artifact-less image.

Operational notes:

- Idempotent by construction: artifact keys digest the full input closure
  (package versions, data content sha, certification fingerprint), so the
  run plans against the store and computes only misses. A re-run against a
  warm store is a fast no-op. Version bumps rotate the keys and trigger
  recompute automatically — there is no staleness to manage.
- Uploads are write-once, by policy, not accident: an existing store
  object is never overwritten by anything, including `--force` (which
  recomputes and re-verifies but uploads nothing for existing keys). This
  buys concurrent-warmer race safety, artifact auditability (verified
  bytes can never drift), and protection against stale-code runners
  clobbering trusted artifacts. The heal procedure for a bad artifact is
  therefore always: delete its object from the bucket, then re-run the
  precompute — deletion turns the key back into an ordinary miss, and the
  next deploy's precompute step for that country recomputes it before the
  deploy leg builds the image.
- A determinism check runs whenever baselines were computed: for each
  level that computed any, one uploaded baseline is compared column by
  column against an independent fresh run. The run fails if they differ.
- The final stdout line `MANIFEST_DIGEST=<digest>` names the published
  deploy manifest; the deploy pipeline consumes exactly that line.
- Only pure default requests read the baked folder: any request naming an
  explicit `data` dataset or pinning a `data_version` bypasses it (see
  `_load_dataset` in `simulation_runtime.py`).
- Every run whose region has a dataset level (US national, group of states,
  state or congressional district; UK-wide, group of nations, nation or
  UK local area)
  reads its year file from its prebuilt folder when the image has one for the requested year and .py's year-file
  reuse checks accept it (see `prebuilt_dataset_folder` in
  `prebuilt_cache/levels.py`). A district reads its state's file. Otherwise
  a US state or district run downloads its state's source file from the
  bucket the image names in `US_STATE_SOURCE_BUCKET` and prepares that state
  and year in a temporary folder, which later runs in the same container
  reuse; if the source file is missing or its digest differs, the run fails
  with an error naming the state, the dataset and the path, and nothing falls
  back to the whole dataset (`run_dataset_folder`). Any other run uses the
  data folder's root for the default dataset, or a temporary folder where it
  prepares the full UK dense dataset. A run on a non-default dataset,
  local-area breakdowns included, records which in its `dataset_source`
  attribute: `baked_state` (a US state's file), `baked_local_area` (the UK
  dense dataset's whole file, which local-area runs read) or `on_demand`.
- Known residual, inherited rather than introduced: a data re-release
  under the same revision labels leaves the cached bundle-install layer —
  and therefore the receipt every artifact key derives from — unchanged.
  That staleness class predates the artifact pipeline and lives in the
  bundle install, not the fetch.

## Independent API v2 segmentation and cache

The separately named v2 application has its own implementation under
`run_execution/` and `prebuilt_cache/`. It does not call the v1 segmented-run
or precompute modules described above.

For an eligible US national report, the coordinator starts baseline and reform
as separate logical simulations. Each logical simulation starts 20 calls to
`SimulationSegmentWorkerUS.run_single_simulation_segment_us`, then validates and concatenates their
dtype-preserving entity tables. This produces 40 region-group calculation
invocations per report while keeping two simulation runs and two output
files. `segmented=false`, US subnational requests, and cliff analysis use the
single-container API v2 path.

A UK-wide simulation is split the same way, into the groups of
`constituency/<code>` codes that `prebuilt_cache/partition.py`'s
`UK_REGION_GROUPS` lists for its dataset: 20 on the UK-wide dataset, and 40
on the local-area dataset a UK local-area report reads. Each part is
calculated by `SimulationSegmentWorkerUK.run_single_simulation_segment_uk`,
and keeps the households of its constituencies, through the row filter .py
gives each constituency. A part's index is below `MAX_SEGMENT_COUNT`, the
longest list's length (40); a whole-US run keeps its 20 parts. Each part's output plan adds two
household columns, `equiv_hbai_household_net_income_ahc` and
`total_wealth`. A national UK report then calculates the household income
and wealth tenths and both relative poverty flags again over every household,
with policyengine-uk's own formulas, so its figures equal a whole run's.
Nations, constituencies, local authorities and reforms of parameters under
`UK_UNSPLIT_POLICY_PREFIXES`, which the UK model totals over every household,
are calculated whole. Before a part keeps its own households,
`run_execution/uk_part_data.py` checks that the loaded dataset carries what
the parts and the merge rely on: on every household, the UK totals of
corporate sector wealth and consumption, which policyengine-uk would otherwise
take from the households simulated; the stored person columns
`attends_private_school` and `months_since_last_birthday`; households listed
in ascending `household_id`; and a constituency one of the parts names. A
part fails on any other data. The API v2 cache
precomputes each part's current-law result beside its dataset's year file,
and both it and the deployed worker's check calculate parts the same way, so
a release that fails any of these checks stops the cache build. A calculation with a
labor-supply response is split like any other, because each person's response
depends only on their own household. A US baseline that sets only labor-supply
parameters is calculated as current law, with zero responses, so it reads the
precomputed baselines where they exist. A simulation run's own cliff calculation
(a worker call whose context names its cliff result) is split into the same 20
region groups whenever the run's own calculation is: its cliff gap and share
are weighted sums of the merged person rows.

A worker, whose call names its simulation run, writes its file to the
simulation output bucket (`V2_SIMULATION_OUTPUT_BUCKET`), under
`simulation-runs/<environment>/<country>/<simulation_run_id>/output-<SHA-256>.parquet`,
and records that URI as its simulation run's `output_uri`. That bucket deletes
nothing; its lifecycle moves an object to Coldline after 90 days. Its planned
input goes to the API v2 artifact bucket (`V2_RUN_INPUT_BUCKET`), which
deletes every object 30 days after it is written. See "Where output files are
kept" and "Detailed-save calls on the run tables" in
`docs/migration/api-v2-workers.md`.

After dispatching both logical simulations, the coordinator checks both Modal
calls with nonblocking result probes on every polling pass. It does not wait
for baseline before checking reform. Both simulations share one 4,800-second
wait window, the longest simulation worker timeout, that opens when the
coordinator starts, so coordinator setup comes out of that window. The first
failed simulation supplies the report run's failure. When a simulation fails,
when the window closes, or when the coordinator itself fails after starting a
worker, the coordinator fails its report run and leaves every started worker
to finish its simulation run, since other report runs may name that run and
reuse its output. A segmented worker stops the region-group calls it owns once
its simulation run was failed or no longer records its call. An error while
reading or updating a simulation run is logged with its identifiers and never
replaces the failure that caused it. Expected input failures retain their typed code and message.
Unexpected exceptions are reported once, in full, and persisted as their
redacted cause (type, stage, simulation role and redacted message) followed
by the same correlation ID.

API v2 deployments run `src/modal/prebuilt_cache_app.py` against the
dedicated `V2_PREBUILT_CACHE_BUCKET`. It publishes five annual datasets
(2026, 2027, 2025, 2028 and 2029), 100 current-law US baseline files (one per
year and group of states) and, for
each state region whose requests load a dataset other than the bundle
default, the state's year file of that dataset, prepared from its households
alone, and the state's current-law baseline computed on it (one of each per
state and year), and emits `PREBUILT_CACHE_MANIFEST_DIGEST=<sha256>`. Baseline files have the names .py
saves and loads them under (`Simulation.storage_id`, which includes the SPM
selection's digest). Stored files are never replaced: a run computes only
missing files, takes no `--force`, and publishes the manifest only once a
determinism check of the planned baselines has a recorded pass. That check
loads one baseline of each level (a group of states and a state): the first
the run computed of that level, else the level's first planned one. It
compares each with a fresh calculation. State baselines start only
after the state year files are built, since each is computed on its own. The
state year files are prepared from one source file per state, which this
bucket holds at the same `state-sources/` paths as the older workers' bucket;
the US worker image names this bucket in `US_STATE_SOURCE_BUCKET`, and a
worker's deploy check requires every state's source file to be there. Like the v2
workers, its image and functions mount only the read-only
`pe-uk-private-hf-read-token` Hugging Face secret, which supplies
`HUGGING_FACE_TOKEN`, and
`policyengine-v2-worker-gcp-credentials`; the US data it reads comes from the
public `policyengine/populace-us` dataset repository, and its image's install
step, which has that secret, also installs the UK data, since one image
builds either country's cache. The plan comes from
the level handlers in `prebuilt_cache/levels*.py` and the cache's own levels in
`prebuilt_cache/cache_levels.py`. The US worker image downloads and verifies
the manifest's files during image construction, each into the prebuilt folder
its manifest entry names: the 105 national files into
`prebuilt/us/<default dataset>/all/`, and each state dataset into
`prebuilt/us/<dataset>/<state>/` under the year file's own name, with the
state's baseline (a `state_baseline` manifest entry) beside it. The
deploying machine passes the image build the years and file counts to expect,
and whether each state file has a baseline (`expected_cache_contents`). The
release validation checks the recorded manifest, hashes the first year's
first group baseline and first state baseline, and requires a real
calculation to load each without recomputing it. The cache summary it
reports counts only the 5 national datasets and 100 group baselines; the
deployment's check of every worker's report (`validate_v2_worker_release.py`)
compares only its manifest digest. Worker
validation also calculates a US household under a nonempty CTC reform using
the frontend interval format `2026-01-01.2100-12-31`. The separate v2 version
manifest records no cache for a version: its `cache` fields are null.
Entries written before 2028 and 2029 were added hold the US cache's digest
and counts, which `PrebuiltCacheRelease` still reads.

The same app builds the UK cache when given `--country uk`
(`.github/scripts/build-prebuilt-cache.sh <environment> uk`), which the
deploy job runs after the US build. For each UK precompute year it publishes
two year files, the default dataset's and the dense dataset's that the
release routes constituency and local-authority regions to, and the UK-wide
current-law baseline computed on each, and the current-law result of each
part beside its dataset's year file: eight year files, eight UK-wide
baselines and 240 part results (20 and 40 parts a year) for 2026 to 2029.
They are
listed in a manifest of their own, which names `uk`,
and the deploy job passes its digest as `PREBUILT_UK_CACHE_MANIFEST_DIGEST`.
The UK worker image downloads and verifies them into
`prebuilt/uk/<dataset>/all/`, checking the manifest against that variable.
The UK worker's deploy check loads both 2026 UK-wide baselines, the
national one and then the dense one, then the first part's 2026 result on
each dataset with parts, as cache hits, and the release
validation requires the UK worker to report that digest
(`--uk-cache-manifest-sha256`), as it requires the US worker to report the
US digest. At run time a UK-wide current-law baseline, on either dataset,
and a part's current-law calculation get the ID their precomputed file is
stored under; a group of nations gets a fixed ID with no precomputed file; the four nations, one-nation local-area
runs and reforms keep random IDs. The UK worker's snapshot hook runs one
warm-up calculation: Northern Ireland's 2026 reform with income tax's basic
rate at 21%, on the default dataset's year file the image holds.

The prebuilt files are an optimization, not required state for a calculation:
an absent file causes a normal calculation, and a file missing planned output
columns is recalculated. The state source files are required: a state or
district run in a year without a prebuilt file fails without its state's. Only empty-policy baseline calculations at a level
`cache_levels.py` lists are eligible to read it: a group of states against
the bundle's default dataset, a single state on its state year file (the
state-level dataset), a UK-wide run on the UK default or dense dataset, or a
part of a UK-wide run, whose cache identity names that year file's identity. Reform calculations
never read a baseline file.

## Observability

`policyengine-observability` 3.x emits structured request, operation,
error, and timing logs. The deployment workflow supplies the log project and
name separately from the OpenTelemetry collector endpoint, so this service
does not embed a destination or Google Cloud identity in its source.

Modal writes structured JSON immediately to standard output and also sends it
through a bounded background queue to Cloud Logging. Modal's injected OIDC
identity is exchanged through the dedicated `modal-api-v1` Workload Identity
Federation provider, whose conditions admit only the API v1 gateway and
versioned executor application names in the approved environments.

Modal captures container output and exposes it through the app logs UI and
CLI. Useful `policyengine-observability` checks after deploying:

```bash
modal app logs policyengine-simulation-gateway --tail 100
modal app logs policyengine-simulation-gateway --tail 100 --search policyengine.observability
modal app logs policyengine-simulation-py<version> --tail 100 --search run_simulation
modal app dashboard policyengine-simulation-gateway
```

If using Modal source filters, include both standard output and standard error.
