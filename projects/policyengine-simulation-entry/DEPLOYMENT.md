# Simulation deployment

The Simulation Entry service is deployed to Cloud Run as one layer of the
simulation API deployment. This document describes the deployment model only.
Concrete cloud projects, identities, IAM bindings, domains, and secret
resources are managed through private operator documentation.

## Infrastructure

Initial cloud infrastructure is configured once by an authorized operator. It
is intentionally not provisioned by a script in this repository.

The deployment environment must provide:

- an image registry and Cloud Run services;
- separate `beta` and `prod` runtime identities;
- GitHub workload identity federation with narrowly scoped trust;
- protected environment configuration and secret storage; and
- domain and traffic-management configuration.

Credential values belong in the cloud secret store. They must not be committed
to the repository or stored as plain GitHub variables. The deployment workflow
receives only the configuration needed to reference those protected resources.

### Google Cloud login rule

GitHub jobs sign in to Google Cloud through workload identity federation, as
the deploy service account. Google Cloud's rule for that login accepts a job
only when it runs from `main`, in the `beta` or `prod` environment, and is
defined in one of these workflow files:

- `.github/workflows/simulation-deploy.reusable.yml`
- `.github/workflows/simulation-rollback.yml`

The rule names the file that defines the job: for a job in a reusable
workflow, the reusable file, not the workflow that calls it. An authorized
operator keeps the rule in Google Cloud, outside this repository. So before
another workflow file signs in, or one of these is renamed, the operator
changes the rule, and the pull request changes this list. A test in
`tests/test_simulation_rollback.py` compares the list with the workflows that
sign in, but it can't read the rule.

## Simulation database

The simulation service connects to the Postgres database that holds the
Public API's tables, with its own login role. This repository has no schema
or migration chain of its own: the Public API's migration chain creates and
changes those tables, and the Public API's privilege manifest grants the
role what it may do on them.

The deploy step resolves the Secret Manager secret named by the
`SIMULATION_SERVICE_DATABASE_URL_SECRET_NAME` environment variable to its
newest enabled version and mounts that version as
`SIMULATION_SERVICE_DATABASE_URL` on every deploy. The deploy service
account must be
able to list the secret's versions (`gcloud secrets versions list`), as for
the other runtime secrets, and only the entrypoint's runtime service account
may read it. A missing or invalid name, or a secret with no enabled version,
stops the deploy before `gcloud run deploy` runs.

So before the first deploy that carries this connection, each environment
needs, in order: the Public API's tables the service writes, migrated in that
environment's database; the service's login role, with the grants the Public
API's privilege manifest declares; the role's URL stored in Secret Manager,
readable by the runtime service account; and the `beta` or `prod`
`SIMULATION_SERVICE_DATABASE_URL_SECRET_NAME` variable naming it. Without the
variable the deploy stops at once; without the tables, the role or its grants
the candidate check below fails.

`GET /ready` reports, under `simulation_database`, whether the check of the
database succeeded within three seconds (`reachable`; false when the
database wasn't reached, refused the role's login, or didn't answer in time)
and whether its role holds every privilege the service needs
(`has_required_privileges`; null when the check failed; the list is in
`libs/policyengine-simulation-persistence`). The route is public, so it says
only yes or no. The service's log says why: a `simulation_database_unreachable`
message names the error's type and the database driver's error with its
SQLSTATE code, when the database sent one (`28P01` for a refused password,
`57014` for a statement timeout), and `simulation_database_missing_privileges`
messages name each privilege missing, such as `INSERT on reports` or
`UPDATE (modal_call_id) on report_runs`. A check
that reached the database answers every request for 30 seconds, so repeated
requests don't each take a database connection; a failed check isn't reused,
so the next request checks again. The
database does not change the readiness status, because no old-gateway
route uses it. The candidate smoke check
(`REQUIRE_SIMULATION_DATABASE_ACCESS=true`) requires the database reached with
every privilege held, which shows that the role's URL reached the revision and
that the role holds its grants, and points to the revision's Cloud Run logs
when it fails. While the check
fails, as it does for a cold candidate that hasn't reached its database yet,
it asks again, up to six requests in all; a database that answers with a
privilege missing fails at once. The stable
and rollback checks don't require it, because an older image may not use the
database.

## Household calculations

`POST /household-calculations` and `GET /household-calculations/{id}` read
the Public API's household, policy and catalog rows and write
`household_jobs` through the simulation database above, and call the v2
workers' household functions on Modal. Every deploy gives the entrypoint:

- `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, the newest enabled versions of
  the Secret Manager secrets the `beta` or `prod` variables
  `MODAL_TOKEN_ID_SECRET_NAME` and `MODAL_TOKEN_SECRET_SECRET_NAME` name,
  mounted once. The Modal client reads the token from those names. A
  missing name stops the deploy.
- `SIMULATION_V2_MODAL_ENVIRONMENT`, the deploy's Modal environment
  (`staging` or `main`), and `SIMULATION_V2_MANIFEST_NAME`,
  `simulation-api-v2-version-manifest`: where the household routes read the
  v2 version manifest and find the household functions.

Without the database URL or the Modal environment the routes answer 503
(`not_configured`). They use the worker of the .py version a request names,
or the manifest's default worker when it names none (see "The .py version a
request runs on").

The household routes call each household function's name as a method of
its country's Modal class (`HouseholdWorkerUS`, `HouseholdWorkerUK`), whose
containers start from a memory snapshot with the household model loaded.
An app deployed before the classes, which has only plain functions of those
names, can't serve household calculations. In production,
each household class keeps one container running, and stops extra
containers after ten idle minutes; staging keeps none, with Modal's 60
seconds. Each caller of the reusable deploy sets these with the
`household_function_min_containers` and
`household_function_scaledown_window_seconds` inputs. After the default
moves, `lower_replaced_household_containers` sets the default's household
classes to that minimum, leaves the app of the version before the default as
it is, since API v1 is normally on that version until it is upgraded, and sets
every other deployed v2 app's classes and functions to 0. The executor's README
describes the job and the cases it leaves to the next deployment.

### The .py version a request runs on

API v1 and API v2 requests both run on the .py version API v1 is deployed
with. Each request to the report, simulation, re-run and household
calculation routes may name `policyengine_version` and
`country_package_version`, and runs on the v2 worker of that .py version
(rule `sim.entry.requests-run-on-the-named-version`), as a gateway job does.
A version the v2 version manifest has no worker for is refused with 400
`unknown_policyengine_version`, and a country package version that release
doesn't install with 400 `country_package_version_mismatch`. A request that
names no version runs on the manifest's default.

So deploying a newer .py version here changes nothing for a caller that names
its version: every version's v2 app stays deployed, and a deployment removes no
version from the manifest. Its requests move when API v1 is upgraded. Three
things follow:

- **What the service sends must suit API v1's version too.** That version's
  app stays as the commit that last deployed it left it, and refuses a field
  it doesn't know. A change to what the service sends a worker has to work on
  the app API v1 is on as well as on the new one.
- **Once API v1 names its versions, this service can't go back** to a release
  from before the two fields, which refuses them with 422.
- **A manifest started again must hold API v1's version.** An operator who
  restarts a missing manifest publishes that version's worker too (the
  executor's README gives the steps), or every API v2 request is refused.

### The staging household check

Every staging deployment runs `staging_household_check` after the v2
default has moved: `.github/scripts/simulation-staging-household-check.sh`
calculates the stored staging household that the `beta` variable
`SIMULATION_STAGING_HOUSEHOLD_ID` names, through the candidate's tagged URL,
with the authenticated tests' client credentials, and requires its job to
succeed within ten minutes. `deployment_ready` requires the check to pass in
staging, so a failure stops the production deployment. The household must
be a US household stored in the staging Public API with a default year; each
run adds one `household_jobs` row for it. An empty or malformed variable
fails the check.

## Economy reports and simulations

`POST /reports` and `POST /simulations`, and their reads, use the same
database, Modal token and v2 manifest settings as the household routes. A
report joins its sides' simulation runs by version set (C1 · 24's answers 4
and 5), not by their output files, so the service needs no simulation
output bucket setting and no storage permission. The coordinator and workers
get the bucket they write those files to, `V2_SIMULATION_OUTPUT_BUCKET`, from
the Modal secret the API v2 secret sync writes.

### The staging economy check

Every staging deployment runs `staging_economy_check` when the household
check runs: `.github/scripts/simulation-staging-economy-check.sh` sends a
small report request, current law against current law for `country/wales`
in 2026, on the bundle's local-area dataset
(`data_source: "local_area_dataset"`), through the candidate's tagged URL
with the authenticated tests' client credentials (`POST /reports`), then
forces a new run of the report (`POST /reports/{report_id}/runs` with
`{"force": true}`), follows that run through `GET /reports/{report_id}`, and
requires it to succeed within 30 minutes. The run also calculates Wales's
constituencies and local authorities, and the coordinator fails it unless
both area levels have rows or withheld codes, so its success covers them.
The report is found by key, so on versions an earlier check ran on, the
request ends on that check's report run and calculates nothing; the forced
run, which nothing joins, is what calculates on every deploy: both
simulations on the release's workers and the comparison on its
coordinator. Both requests need `simulation:submit`. `deployment_ready`
requires the check to pass in staging, so a failure stops the production
deployment. Each run adds a forced report run and its two simulation runs
to the staging database; a .py version's first check also adds the
report's ordinary run, on one simulation run for both sides (current law
compared with itself), which calculates as well.

## Candidate qualification

For each eligible revision, the workflow first deploys `beta`
candidates for the Cloud Run entrypoint, Modal gateway, and versioned Modal
executor. Each deployment job runs its own service unit tests. Only after all
three jobs pass does the workflow publish routing and run integration and
authentication checks through the complete request path. Beta entrypoint
qualification uses Cloud Run's generated tagged revision URL and does not
require a custom domain.

The `prod` environment follows the same sequence automatically, but cannot
begin until every `beta` deployment, routing, integration, authentication,
promotion, and revision clean-up job has succeeded, so a failed staging
clean-up also stops the production deployment. A run from a branch other than
`main` can't qualify a candidate in either environment (see "Promotion and
rollback"). Both environments' tests use the tagged candidate URL, so the
currently serving revision remains unchanged during qualification.

## Promotion and rollback

Both `beta` and `prod` promote, `beta` only for a run from `main`. After an
environment's complete suite passes, the workflow verifies that the exact
tested revision belongs to that environment's service and is ready. It also
checks that stable traffic still points to the revision recorded before
deployment. If those checks pass, it assigns all stable service traffic to the
tested revision.

In `beta`, promotion keeps the staging service's stable URL on the revision
that passed the staging tests, so staging callers of that URL, such as
API v1's staging service, reach the build the deployment tested. Rule
`sim.deploy.staging-promotes-tested-revision` requires it.

The workflow then checks the stable generated Cloud Run URL. It uses the
runtime revision header to prove that the stable URL reaches the exact revision
that passed candidate tests, and it repeats the deployed authentication checks.
If an immediate post-promotion check fails, the workflow restores the exact
previous revision recorded before deployment and fails visibly.

After a successful promotion and deployment, the workflow deletes the
service's older revisions. It keeps only the promoted revision and the one it
replaced, which `simulation-rollback.yml` can route back to.

To roll back a finished release, start `simulation-rollback.yml` from `main`
with `target` and either `deploy_run_id` or `policyengine_version`, and with
`entrypoint_revision` to move Cloud Run traffic back too. Before it changes
anything, the run signs in to Google Cloud and reads the service's URL and
current revision. It stops, with Modal routing and Cloud Run traffic as they
were, when the sign-in or the read fails, when the service has no URL, or when
`entrypoint_revision` is given and no single revision serves all traffic. It
then restores Modal routing, moves the traffic when `entrypoint_revision` is
given, and checks that the stable URL serves the restored release. A step that
fails after the routing change doesn't undo it.

While the Google Cloud login fails, a finished release can't be rolled back,
its Modal routing included: only the deployment and rollback workflows may
write routing. A run with `resolve_pending_publication`, which undoes only an
unfinished routing publication, doesn't sign in to Google Cloud. The
executor's README, under "Routing publication and rollback", describes the
three kinds of restore.

The deployment workflow can also be started manually, but only a run from
`main` can deploy staging. The `beta` environment doesn't restrict which branch
a run may come from, but the Google Cloud login rule for this repository's
GitHub runs accepts only `main`. A run from another branch fails in the job
"Validate pre-provisioned API v2 runtime access", so it never deploys or tests
an entrypoint candidate or the API v2 workers, and the `prod` environment
accepts only `main` as well.

Don't start a run from another branch. Its executor and gateway jobs sign in to
Modal with a GitHub secret, not to Google Cloud, so they can still replace the
staging Modal environment's gateway, and its executor of the same
policyengine.py version, with the branch's. The next deployment from `main`
replaces the apps it deploys.

As a second safeguard, the workflow passes
`promote_entrypoint: ${{ github.ref == 'refs/heads/main' }}`, so a run from
another branch wouldn't move the staging service's Cloud Run traffic or delete
revisions, even if it could sign in. That check reads the branch's own copy of
the workflow, so it doesn't stop a branch that edits it. A branch restriction
on the `beta` environment would refuse such a run's deployment jobs, the
executor's and the gateway's included.

Deployment concurrency prevents two releases from changing the entrypoint
service simultaneously. Promotion never targets `LATEST`.

This traffic change applies only to the Simulation Entrypoint Cloud Run
service. API v1 revision traffic and its choice between direct Modal access and
the Cloud Run entrypoint remain separately controlled.

## Service URLs and domains

Cloud Run provides a stable service URL and tagged candidate URLs. Beta uses
those generated URLs; it does not require a custom hostname.

Production uses a persistent canonical hostname served by a separately managed
global external HTTPS load balancer with a serverless Cloud Run backend. The
load balancer follows the service's stable traffic assignment and is not
recreated for each release. The deployment workflow receives the canonical
URL as protected environment metadata and verifies it after every production
promotion, in addition to checking the generated stable URL.

Domain ownership, load-balancer creation, DNS publication, managed TLS
activation, and infrastructure administration are one-time operator actions
governed by private runbooks rather than committed bootstrap scripts in this
public repository. Direct Cloud Run domain mapping is not the production edge.

## Caller permissions

The deployment workflow passes each environment's
`SIMULATION_ENTRYPOINT_ENFORCE_PERMISSIONS` GitHub variable to Cloud Run. An
unset or empty variable deploys `0`, which records callers that lack a route's
permission but lets them through. `1` rejects those callers with 403. Any other
value fails the deployment before Cloud Run changes. A new value takes effect
at the next entrypoint deployment, which `prod`, and `beta` for a run from
`main`, promote to stable traffic once their tests pass. A `beta` value
therefore applies to every caller of the staging stable URL as well as to the
deployment tests. The route permissions are listed in `README.md`.

### Auth0 prerequisites

Complete these steps in an environment's Auth0 tenant before setting its
variable to `1`:

1. On the Auth0 API whose identifier is the entrypoint's
   `SIMULATION_ENTRYPOINT_AUTH_AUDIENCE`, define the permissions
   `simulation:submit` and `simulation:read`. Enable RBAC and **Add
   Permissions in the Access Token**.
2. Grant permissions on that API to every client that calls the entrypoint:
   - the API v1 machine client: `simulation:submit` and `simulation:read`;
   - the deployed test client (`SIMULATION_ENTRYPOINT_TEST_AUTH_CLIENT_ID`),
     which the authenticated deployment tests and the beta integration suite
     use: `simulation:submit` and `simulation:read`.
3. API v1 requests one token for its `GATEWAY_AUTH_AUDIENCE` and presents it to
   both the old Modal gateway and this entrypoint. The RBAC settings and grants
   above therefore apply to the same Auth0 API the old gateway uses. Review
   every existing client of that API, and grant permissions to each one that
   calls the entrypoint. The old gateway does not check these permissions, and
   the entrypoint's own old-gateway client (`OLD_GATEWAY_AUTH_CLIENT_ID`) needs
   none of them.

### Enabling enforcement

1. Deploy with the variable unset or `0`, and complete the Auth0 setup.
2. Watch the `prod` service for `simulation_entry_permission_missing` events
   with `enforced=false`. Each one names the missing permission and the
   caller's `client_id`. Only `prod` is certain to receive requests from every
   real caller: the staging stable URL receives requests only from the staging
   callers configured to use it, and tagged candidates only from the
   deployment tests, so `beta` events cannot show every missing grant. Access
   tokens issued before a grant do not carry it, so wait at least one
   access-token lifetime after the last grant with no new events.
3. Set the `beta` variable to `1` and deploy.
4. Set the `prod` variable to `1` and deploy. No deployment test sends API v1's
   own token, so step 2 is the only check that API v1 holds its grants.

To roll back, set the variable to `0` and deploy. The regular deployment
rebuilds and tests `beta` before `prod`.
