# PolicyEngine simulation persistence

Database sessions and table models for the simulation service (the
Simulation Entrypoint on Cloud Run) and the v2 Modal runtime. The service
connects to the Public API's Postgres database with its own role, and writes
rows in tables the Public API's migration chain creates. This repository has
no schema or migration chain of its own.

This library holds sim's one set of models of the Public API's tables. The v2
Modal coordinators, workers, household functions and stuck-run sweep write
the run tables and the result tables through the worker stores in
`worker_stores/`, which import these models and connect as the Modal worker
role (`policyengine_v2_modal_worker`). The v1 `run_simulation` code (the old
gateway and `src/modal/app.py` with its modules) imports none of this
library. The temporary comparison tables have
their own models in the worker stores, until the comparison path is
removed.

## Sessions

`engine.py` keeps each engine to itself and hands out `sessionmaker`s.

`create_simulation_session_factory` builds the runtime sessions from the
canonical `postgresql://` URL the deployment stores, selecting the psycopg 3
driver. They share a small pool, check connections before use, and never
prepare server-side statements, so the same URL works through Supabase's
session and transaction poolers. A malformed URL raises `ValueError` without
repeating the URL, which holds a password.

`create_unpooled_session_factory` builds the sessions the v2 Modal calls and
the comparison path use, from the same URL check: it keeps no pool, so each
operation's session ends with its connection and a call that spends most of
its life calculating holds no pooler slot, and it waits 10 seconds to connect.
The worker stores' `create_worker_session_factory` returns these.
`create_single_connection_session_factory` keeps one connection that its
sessions and schema reads take turns on, for a short task such as the API v2
deployment check. `dispose_session_factory` closes a factory's pooled
connections.

`create_session_factory` turns an engine into a `sessionmaker`, for tests that
build their own engine. Attributes keep their values after the transaction
commits, apart from one set to a SQL expression such as `func.now()`, which
must be refreshed before the session closes. `bounded_session` runs one
transaction on such a factory with a `statement_timeout` local to it. The
classes declare no relationships, so a session doesn't order inserts by foreign key: flush a
referenced row before adding the row that names it.

## Tables

`tables.py` models, as SQLAlchemy ORM mapped classes, the seven tables the
service creates rows in: `Simulation`, `Report`, `SimulationRun`, `ReportRun`,
`BudgetWindowRun`, `HouseholdJob` and `CliffImpact`, for `simulations`,
`reports`, `simulation_runs`, `report_runs`, `budget_window_runs`,
`household_jobs` and `cliff_impacts`. `household_run_tables.py` models the
two tables of household runs, `HouseholdRunVariables` and
`HouseholdRunCalculation`, for `household_run_variables` (the variables a
household report's simulation run calculates) and
`household_run_calculations` (a run's extra calculations of other variables,
or across axes). `table_values.py` holds the column limits and run states the
models use, such as `MODAL_CALL_ID_LENGTH` and `SimulationStatus`;
`tables.py` re-exports them.
They derive from `ServiceBase` in `orm_base.py`, and their tables are in
`service_metadata`, which names the `public` schema so writes reach those
tables whatever the role's `search_path`.
Each model matches the table the Public API's v2 migration chain builds:
every column with its type, nullability and server default, and every
constraint and index under the chain's name. The models only describe the
tables; runtime code never creates or changes them. Status and other enum
columns use the `StrEnum` classes beside them and store each member's value.
A Python `None` in `simulation_runs.household_result`, `household_jobs.result`,
`household_jobs.household_situation`, `household_jobs.policy_parameter_values`
or `report_runs.spm_provenance` is stored as SQL `NULL`, not JSON `null`, so
a query for `IS NULL` finds a run with no result.

Each service writes only its own tables, and the foreign keys between them
stay: 19 keys name rows API v1 writes in its policies, dynamics, households,
datasets, regions and model catalog tables. PostgreSQL
checks each of them on insert, as the referenced table's owner, so the
service's role needs no privilege on those tables for it, and a row naming
one that doesn't exist fails with SQLSTATE `23503`. `referenced_tables.py`
models those tables, in `referenced_metadata`, by their `id` alone, the column
every key names, so SQLAlchemy can declare the keys; nothing reads or writes
through them. Code
that builds the models' tables in a test database creates
`referenced_metadata`'s tables first.

A report run names the two simulation runs it compares
(`baseline_simulation_run_id`, and `reform_simulation_run_id`, empty for a
household report with only a baseline). A report with a `budget_window_size`
is calculated as a `budget_window_runs` row with one report run per year; each
year's report run names that row and its year, and belongs to the same report.

A report's `type` names its kind: `economy` for a single-year economy report
(`ECONOMY_REPORT_TYPE`), `budget_window` for a budget window
(`BUDGET_WINDOW_REPORT_TYPE`) and `household` for a household report
(`HOUSEHOLD_REPORT_TYPE`). The service writes it on every report it creates,
and API v1's table requires it: `ck_reports_type` allows only those three, and
requires `household` exactly when the report names a household and
`budget_window` exactly when it has a `budget_window_size`. A report's
definition key keeps its own `report_type`, `economy` for a budget window too,
so the type changes no key.

`CliffImpact` is one cliff calculation of a simulation run. The service inserts
a row pending and records the Modal call it starts; the Modal worker role claims
it and records the run's cliff gap and cliff share, or the failure. A run has at
most one calculation that hasn't failed (`uq_cliff_impacts_unfailed`), so
identical requests join it, and a failed one stays recorded. Deleting a run
deletes its calculations.

## Result tables

`result_tables.py` models the twelve result tables the Modal worker role
inserts into, in `result_metadata`, as completely as `tables.py` models the
service's: `budget_summary`, `decile_impacts`, `intra_decile_impacts`,
`program_statistics`, `congressional_district_impacts`,
`constituency_impacts`, `local_authority_impacts`, `withheld_area_codes`,
`labor_supply_responses` and `labor_supply_decile_responses` belong to a
report run (all but the labour supply tables also name its two simulation
runs), and `poverty` and `inequality` to one simulation run. Their keys name
the models of `report_runs` and `simulation_runs` in `service_metadata`, so
code that builds the tables in a test database builds those first. The
worker stores' `report_run_results.py` builds their rows from a report
run's economy output.

## Input tables

`input_tables.py` holds read-only models of API v1's tables a
calculation is read from: `households`, `policies`, `dynamics`, `parameters`,
`parameter_values`, `dynamic_parameters`, `dynamic_parameter_values`,
`regions`, `datasets`, `tax_benefit_models` and
`tax_benefit_model_versions`, in `input_metadata`. The service only reads them, with `SELECT`. Each names only
the columns the service reads and its primary key, `id`, which a mapped class
needs, so they are not models of the whole tables,
and they are kept apart from the models of the tables the service writes
(`service_metadata`) and from the tables those name by `id` alone
(`referenced_metadata`).

## Household jobs

`household_job_records.py` holds the simulation service's reads and writes
for a household calculation, one `household_jobs` row. The service finds the
catalog version by country and .py version (`read_catalog_version_id`) and
the stored household in its country (`read_stored_household`), creates the
job `pending` with no Modal call ID, naming its policy and dynamic
(`insert_household_job`); a job of a household given in the request names no
household, policy or dynamic and keeps the situation and parameter values in
`household_situation` and `policy_parameter_values`,
starts the household function's call, then records the call's ID
(`record_household_call`), or fails the job at once when Modal refuses the
call (`fail_unstarted_household_job`). Both updates apply only while the job
is still `pending` with no call ID, and set `updated_at` themselves. A job
naming a household, policy, dynamic or catalog version that does not exist
is refused by its foreign key with SQLSTATE `23503`;
`HouseholdJobReferenceError` names the column. Each function takes an ORM
session, so the caller chooses the transactions. `HouseholdJobStore` runs
them as the Simulation Entrypoint does, each step in a session and
transaction of its own: `read_inputs` reads the catalog version, the
household, and the policy's and dynamic's values combined
(`read_simulation_reform`) together, `read_catalog_version` reads the catalog
version alone for a household given in the request, and `create_job`, `record_call`, `fail_unstarted` and `read` each write or
read the job. `insert_household_job` flushes the new row, so its INSERT runs
before the commit. A `create_job` whose commit fails after that flush raises
`EconomyRecordOutcomeUnknownError`, as the economy and household report
creates do: PostgreSQL may have applied the commit, so the job may exist. A
failure during the flush leaves nothing written and is raised as it is.
`HouseholdJobStore.from_session_factory` opens each with `bounded_session`,
which commits when its block ends and sets `statement_timeout` with
`set_config`, local to the transaction, so the database ends a statement that
runs too long and the limit never stays on a pooled connection.

## Economy simulations and reports

`economy_run_records.py` holds the simulation service's catalog reads and
run writes for an economy report, or a standalone economy simulation. It
reads the country's model (`read_model_id`) and a catalog version's region
by code (`read_region`) and dataset by name or ID (`read_dataset`,
`read_dataset_by_id`), and its local-area dataset
(`read_local_area_dataset`): the one default dataset every constituency and
local-authority region of the version uses, or none. It builds a simulation
run `pending` with no Modal call ID (`simulation_run_row`,
`insert_simulation_run`). The Simulation Entrypoint creates every
simulation, report and run by key ("Shared simulations, reports and runs"
below). A row naming one that does not exist is refused by its foreign key
with SQLSTATE `23503`; `EconomyRecordReferenceError` names the table and
column.

`record_report_run_call` and `record_simulation_run_call` record a Modal
call's ID, and `fail_unstarted_report_run` and
`fail_unstarted_simulation_run` fail a run at once, each only while it is
`pending` with no call ID; failing a report run also fails the simulation
runs created for it. `economy_run_reads.py` reads a report, or a simulation,
with its newest run's state.

`EconomyRunStore` runs them as the Simulation Entrypoint does, each step in
an ORM session and transaction of its own (`from_session_factory` opens each
with `bounded_session`): `read_report_inputs` reads the catalog version,
model, region and dataset, and each side's policy and dynamic values
together; `read_simulation_inputs` does the same for one simulation, and
`read_budget_window_inputs` for a budget window's two sides; the writes and
reads each take their own. The catalog rows come from `economy_inputs.py`
(`read_catalog_rows`): the dataset is the region's default, a re-run's
stored dataset by name (`EconomyRequest`'s `dataset_name`), or, for a
report created with `data_source` (`read_report_inputs`'s
`local_area_dataset_name`), the catalog version's local-area dataset; a
request naming two of them is refused with `ValueError` before any read. A
missing region or dataset raises `UnknownRegionError` or
`UnknownDatasetError`, a local-area dataset the catalog doesn't give both
area types raises `LocalAreaDatasetMismatchError`, and a report side's
refused policy or dynamic raises `ReportSideError`, naming the side. A create whose
commit fails after its rows were inserted raises
`EconomyRecordOutcomeUnknownError`: PostgreSQL may have applied the commit,
so the rows may exist.

## Shared simulations, reports and runs

Identical requests, together or a minute apart, end on the same simulation,
report and run rows (C1 · 24). These modules do it:

- `definition_keys.py` builds each record's key: the lowercase SHA-256 of
  a definition's canonical JSON (keys sorted, no spaces, UTF-8, UUIDs as
  lowercase strings, missing values null), with `KEY_VERSION` 1 inside the
  object and in its own column. `EconomySimulationDefinition` keys a
  simulation by its country, policy, dynamic, dataset name, region code,
  year, a null filter and the SPM selection; `EconomyReportDefinition` keys
  a report by both sides' policies and dynamics, the dataset, region, year
  and SPM selection they share, and its budget window size, with no other
  option, and gives its `dataset_independent_key` (the same without the
  dataset) and each side's simulation definition. `HouseholdSimulationDefinition`
  keys a household simulation by its country, policy, dynamic, stored
  household and year, and `HouseholdReportDefinition` a household report by
  its sides (the reform null for the baseline alone), household and year.
  Names and codes, not
  catalog IDs, so a record keeps its key across releases.
- `shared_rows.py` finds a row by its definition or version set, or inserts
  it: one `INSERT … ON CONFLICT DO NOTHING` against the Public API's unique
  index (a simulation's or report's `(key_version, definition_key)`; a
  simulation run's simulation, year, catalog version and versions, or a
  report run's report and versions, among runs that haven't failed and
  weren't forced, outside budget windows), then a read of the row that
  won, retried when that run fails in between (`SharedRowNotSettledError`
  after three tries). A forced run is inserted directly and never looked
  up or joined. `find_or_insert_cliff_calculations` does the same for each
  simulation run's cliff calculation, against `uq_cliff_impacts_unfailed`,
  in simulation run ID order: a run's calculation that hasn't failed is
  found, and otherwise one is inserted pending with no Modal call. A
  keyed report's create (`KeyedEconomyReport.cliffs`, the IDs it proposes)
  or an economy report's re-run (`insert_report_rerun_with_cliffs`) whose
  request asks for cliffs runs it on the two simulation runs of the report
  run it ended on, in the same transaction
  (`find_or_insert_report_run_cliffs`), so a refused calculation writes
  nothing, and returns each side's calculation (`FoundCliffs`). `EconomyRunStore.record_cliff_call` and
  `fail_unstarted_cliff_calculation` record a calculation's call, or fail
  it when Modal refused it, each only while it is pending with no call.
- `keyed_economy_records.py` runs a report's find-or-create in one
  transaction: each side's simulation by key, in key order; the report by
  key; the report's joinable run on the request's versions, joined with the
  simulation runs it names; or else, inside a savepoint, each distinct
  simulation's joinable run (whatever report first calculated it), found
  or inserted, and the report run naming them, a competing report run
  joined with the savepoint rolled back (`find_or_insert_report_run_on_sides`,
  which the keyed re-runs share).
  `find_or_create_household_report` (`keyed_household_records.py`) does
  the same for a household report, its simulations keyed by household, and
  `find_or_create_economy_simulation` for one
  simulation. The answers say what the request inserted, so only it starts
  a Modal call. `EconomyRunStore.find_or_create_report` and
  `find_or_create_simulation` run them in a transaction of their own.
- `keyed_window_records.py` does it for a budget window
  (`find_or_create_budget_window`): each year's simulations by that year's
  key, in key order across every year, so a window year and a single-year
  report of that year share them; the report by its key (window size and
  first year in it); its window run on the request's catalog and .py versions
  that hasn't failed and isn't a recalculation, joined with its year runs;
  or else the window run first (`find_or_insert_window_run`, against the
  Public API's window run index, so a concurrent identical request waits
  for it and joins it), recording its .py version, then every year's side
  runs, found or inserted in simulation ID order, and each year's report
  run (`insert_window_years`, which the window re-runs share).
  `EconomyRunStore.find_or_create_budget_window` runs it in a transaction
  of its own.

## Household reports

A household report calculates one stored household, for one year, under a
baseline and, optionally, a reform. Its report has type `household`
(`HOUSEHOLD_REPORT_TYPE`) and names the household, and each side is a
household simulation (no dataset or region) naming the side's policy and
dynamic.
`keyed_household_records.py` finds or creates the report, its simulations
and its run by key, as an economy report's are (C1 · 24's answer 8);
`household_report_records.py` builds each side's run, `pending` with no
Modal call ID (`household_simulation_run_row`,
`insert_household_simulation_run`). A row naming one that does not exist
is refused as `EconomyRecordReferenceError`.

`HouseholdReportStore` runs the steps in ORM sessions and transactions of
their own, opened by `from_session_factory` with `bounded_session`:
`read_inputs` reads the catalog version for the .py version, the country's
model, the stored household and each side's policy and dynamic values,
combined (`read_simulation_reform`), together, raising
`UnknownCatalogVersionError`, `UnknownHouseholdError` or `ReportSideError`
for the side whose policy or dynamic is missing in the country, is a
dynamic with no values stored, sets parameters the catalog version lacks, or
sets one the other also sets;
`find_or_create_report` raises `EconomyRecordOutcomeUnknownError` when the
commit fails after the rows were inserted; and `record_report_call` and `fail_unstarted_report` use the
economy report run writes.

## Re-running a report or simulation

`economy_rerun_records.py` holds a re-run's reads and writes. A re-run
calculates a stored record again on the request's versions, as a new run, and
changes no `reports` or `simulations` row, which the service's role may not
update: a report keeps its simulations, and each new run records the catalog
version, dataset and region it calculates on.

- `read_report_definition` and `read_simulation_definition` read what the
  record calculates: its kind (`economy`, `budget_window`, `household` or
  `unsupported`), country, year, its region's code and dataset's name, and
  each simulation's policy and dynamic. A report's kind is its `type`; a
  type the service doesn't write, no type, or a type that disagrees with its
  window size or household, such as a budget window stored as `economy` before
  the service wrote `budget_window`, is `unsupported`, so it is not re-run.
  Such a row exists only where API v1's revision `24b571d7d079` has not run
  yet: it sets every report whose type differs from the one its household and
  window size give to that type, and its check `ck_reports_type` refuses such
  a row from then on.
- `insert_report_rerun` joins the report's run on the re-run's versions
  that hasn't failed and wasn't forced (pending, running or succeeded),
  creating nothing, or else creates the report's new run, each side joining
  its simulation's run on those versions that hasn't
  failed and wasn't forced, in any state, or inserting one
  (`find_or_insert_side_runs`, as a keyed create does). A report run another
  request inserts after the lookup is joined, and a savepoint takes back
  this call's simulation runs. An unforced one first takes `lock_reruns_of`,
  a transaction-level advisory lock on the report's ID, so concurrent
  re-runs of one report wait for each other and end on one run. No re-run
  is refused while a run is under way. A forced one (`NewReportRerun.forced`) takes no lock, always
  creates a new run of each side, marked `forced`, and joins none.
  `insert_simulation_rerun` joins or creates the
  simulation's run on the re-run's versions, catalog version and year
  through `shared_rows`, with no lock. Each returns the run, its status and
  whether it created it. When the database refuses the new run's key to the
  record itself, the record was deleted after it was read:
  `RerunRecordDeletedError`.

A budget window's definition also names its newest budget-window run's
years (`WindowYearDefinition`): each year's sides are the simulations of the
runs that year's report run names. `insert_window_rerun` joins or creates
the window's run as the window's create does: unforced (a keyed window's
re-run), it takes the re-run lock and joins the report's window run on the
re-run's versions that hasn't failed and isn't a recalculation, with its
year runs, or else inserts the window run and each year's report run on
its sides' runs, found or inserted. One that recalculates is a forced
re-run, never refused, an extra window run whose year runs and simulation
runs are marked `forced`. Either records the window run's .py version, and
`EconomyRunStore.create_window_rerun` returns the window
run and years it ended on.

A household report's definition also names its household (`household_id`).
`insert_household_report_rerun` joins or creates its run as
`insert_report_rerun` does (C1 · 24's answer 8): unforced, as a keyed
report's re-run is, it takes the same lock and joins the report's run on
the re-run's versions, or else each side joins its own household
simulation's run on those versions (no dataset or region, the report's
year) or inserts one, under a new report run. A forced
one, as every re-run of a household report without keys is (interim answer
B), takes no lock, is never refused, and marks its report run and a new run
of each side `forced`. `HouseholdReportStore.create_report_rerun` runs it
in a transaction of its own and returns the run; the store's `read_inputs`
reads the re-run's household and policies as it does a new report's.

`EconomyRunStore.read_report_rerun_inputs` reads a re-run's catalog rows by
the stored region code and dataset name, and each side's values.
`read_window_rerun_inputs` does the same for a window's two sides.
`create_report_rerun`, `create_window_rerun` and `create_simulation_rerun`
run the inserts in a transaction of their own.

## Reading a policy

`read_policy_reform` (`policy_reform.py`) reads a stored policy as the reform
values a calculation applies, `{parameter name: {period: value}}`: the shape
of the Public API's policy JSON, which the household functions' contract and
the economy requests take. The Public API stores a policy's values against
the parameters of the catalog version it was saved on, so a calculation on
any catalog version applies them by name; a parameter the calculation's
version lacks raises `MissingPolicyParametersError`, naming each one, and a
policy the country doesn't have raises `UnknownPolicyError`.
`read_dynamic_reform` reads a stored dynamic the same way, from the tables
API v1 keeps a dynamic's parameters and values in, apart from a policy's
(`dynamic_parameters` and `dynamic_parameter_values`, whose rows with no
dynamic are current law, which the service doesn't read). A dynamic, like a
policy, belongs to one country, and one the country doesn't have, another
country's included, raises `UnknownDynamicError`. A dynamic with no
parameter values stored raises `DynamicWithoutValuesError` rather than being
applied as current law: API v1 stores no dynamic without values, so its
values are where this release doesn't read them, and a current-law result
would be stored under a key naming the dynamic. `combine_reforms` joins a
simulation's policy and dynamic values, refusing a parameter both set
(`OverlappingReformError`), and `read_simulation_reform` reads both and
joins them, as every simulation does: economy (`read_simulation_values`),
household job and household report side.

Each period is a range, `YYYY-MM-DD.YYYY-MM-DD`, with the stored dates read
in UTC. A value with no end date follows .py's own rule
(`reform_dict_from_parameter_values`): it stops the day before the same
parameter's next later value starts, so once a later bounded value ends
current law applies, and otherwise runs to 31 December 2200, the latest year
a household job or simulation run can be for, where .py stops at 2100. A
start date alone would not do for that last value: policyengine-core reads it
as "from that day on", but policyengine-uk's reform dictionary reads it as
that one day. The executor's
`test_reform_periods_apply_in_2200_only_through_a_stop_in_2200` shows how
both countries' household functions apply each form in 2200, and its
`test_py_reform_dicts.py` pins .py's own periods for the cases the reader's
tests check. The reader gives .py's periods, in .py's order, for the values
in start order, with one difference besides 2200: it leaves out an
open-ended value whose range would end before it starts (one followed the
same day by a later value, or one starting after 2200). .py gives such a
value a range that ends before it starts too. policyengine-core applies that
range on no day, but policyengine-uk refuses it (its `interval_bounds`
raises "ends before it starts"), so a UK calculation given .py's dict fails
where one given the reader's runs. Bounded values starting the same day are
all kept, in start order, as .py keeps them.

## Checking the models against the Public API

Rule `sim.persistence.models-match-public-api`. The PR workflow's
`Public API schema` job checks out the Public API at the commit pinned in
`public-api-commit`, builds its tables with its own v2 migration chain and
grants the privileges its manifest declares
(`.github/scripts/public-api-schema-reference.sh`), then runs the tests
marked `public_api_schema`. `test_public_api_schema` builds the models' tables
from `service_metadata`, then `result_metadata`, in a disposable database,
after the Public API's tables their keys name (`referenced_metadata`, by
`id` alone), and compares the models' tables with the Public API's through
PostgreSQL's catalog (`tests/schema_comparison.py`): every column's type,
nullability and default, every constraint and index by name and definition,
and every enum's values must match, for the service's tables and the result
tables alike. `test_the_input_models_match_the_public_api_columns` builds
the read-only input models' tables in another disposable database and
requires every column they name to exist in the Public API's table with the
same type and nullability; their other columns, defaults, constraints and
indexes are the Public API's alone. `test_service_writes` creates a row in every table
the service writes but the two household run tables, as the service's role,
and `test_household_run_records` writes those two as that role;
`test_modal_worker_writes`, as the
Modal worker role, checks the role's privileges, records a run's state in
each run table, inserts a row in every result table and reads back that a
`None` JSON result is SQL `NULL`. Another test, outside the rule, requires the modelled
tables' foreign keys to API v1's policies, dynamics, households, datasets,
regions and model catalog tables to be exactly the 19
in `tests/public_api_keys.py`, each by its own table, its name and the table
it names, so a key dropped, added, renamed, moved or pointed at another table
shows even if the models follow it. The job then gives the Modal worker role
a login on its database (`.github/scripts/public-api-schema-worker-login.sh`)
and runs the worker stores' tests, whose stores write these tables as
that role. Last, it requires the pinned commit to be on the Public API's
`master` branch, so the models only ever describe a chain the Public API has
merged.

**Choosing the pin.** Pin the Public API commit whose migration chain the
models describe: the merge commit of the Public API change that last
altered a modelled table, or, while that change is still a pull request, its
head commit. Until that pull request merges, the job's last step fails and
says so. A merge commit keeps the pull request's head on `master`; if the
Public API squashes or rebases the pull request instead, its head never
reaches `master`, so move the pin to the commit that landed. The pin may
also move to a later merged commit that alters no modelled table. Every
run and result table sim writes is modelled here, so a change to any of them
moves the pin with this library's models; only the temporary comparison
path's `stage12_evaluation_*` tables, which the worker stores model and
check before each deploy, are outside this comparison.

**Keeping it current.** A sim pull request that changes the models moves the
pin in the same change. The `Public API schema drift` workflow runs the same
tests every Monday, and on demand, against the head of the Public API's
`master`. It fails when the Public API has merged a change to a modelled
table, or to the service role's grants, that the models and the pin haven't
followed yet, and also when the Public API's tables can't be built at that
head; its log says which. When it fails, a second job opens an issue labelled
`public-api-schema-drift`, or comments on the one already open, with the
workflow's own token; the comparison job's token stays read-only. The pin
still moves only in a pull request.

To run the comparison locally, build the reference with the script (it
needs an empty `policyengine_v2_alembic_test` database and a checkout of the
Public API at the pinned commit), then:

```bash
SIMULATION_TEST_DATABASE_URL=postgresql://postgres:password@127.0.0.1:5432/postgres \
PUBLIC_API_SCHEMA_DATABASE_URL=postgresql://postgres:password@127.0.0.1:5432/policyengine_v2_alembic_test \
uv run pytest tests/ -m public_api_schema
```

## The roles' privileges

`SERVICE_TABLE_PRIVILEGES` lists the table privileges the service's role
needs: `SELECT` and `INSERT` on the tables it creates rows in
(`simulations`, `reports`, `simulation_runs`, `report_runs`,
`budget_window_runs`, `household_jobs`, `cliff_impacts`, a simulation
run's cliff calculations, `household_run_variables` and
`household_run_calculations`), and `SELECT` on the policy, dynamic, household
and catalog tables a run reads. `SERVICE_UPDATABLE_COLUMNS` lists the columns
it may `UPDATE` on `simulation_runs`, `report_runs`, `household_jobs`,
`cliff_impacts` and `household_run_calculations`: `status`, `modal_call_id`, `error_message`, `completed_at`
and `updated_at`, to record a Modal call's ID once Modal accepts the call, or
to fail the run when Modal refuses it. On `budget_window_runs` it lists
`status`, `error_message`, `completed_at` and `updated_at`, to fail a window
when Modal refuses one of the first years the service starts. The role holds
`UPDATE` on those columns only, never on a whole table, so the database
refuses any other change to a run. The Public API's privilege manifest grants
them all.

`MODAL_WORKER_TABLE_PRIVILEGES` and `MODAL_WORKER_UPDATABLE_COLUMNS` list what
the Modal worker role needs: `SELECT` on the four run tables,
`cliff_impacts`, `household_run_variables` and `household_run_calculations`,
`SELECT` and `INSERT` on every result table, because a
session's insert reads the row's server defaults back, and `UPDATE` of each
run's, cliff calculation's and extra calculation's state (`status`, `modal_call_id`,
`error_message`, `started_at`, `completed_at` and `updated_at`; a budget-window
run has no call of its own) and of the results its own row holds: a report
run's `spm_provenance` and `data_version`, a simulation run's output file and
`household_result`, a household job's `result`, a cliff calculation's
`cliff_gap` and `cliff_share`, and an extra calculation's `result`. A report run's cliff impact is its two
simulation runs' cliff results. API v1's manifest grants these privileges;
`test_modal_worker_writes` checks that in CI.

`missing_table_privileges` returns each one the connected role lacks, ordered
by table, as `"INSERT on reports"` or `"UPDATE (modal_call_id) on
report_runs"`; it asks PostgreSQL with `has_table_privilege` and
`has_column_privilege`. A table missing from the `public` schema lacks all of
its privileges, a missing column lacks its own, and a role without the
`USAGE` privilege on that schema is told so first (`"USAGE on schema
public"`), since it can use none of its grants. The check doesn't look for
privileges the role holds beyond these: `UPDATE` on a whole table satisfies
each column's check, and the Public API's own privilege verification fails
when the role holds it. Tables and columns are found through PostgreSQL's
catalog, which needs no privilege, through the mapped classes in
`catalog_tables.py`. `missing_table_privileges` takes a `Session`, and
`read_missing_table_privileges` runs it from a session factory, in a
transaction whose `statement_timeout` it sets with `set_config`, local to the
transaction, so the database ends any statement of the check that runs too
long; the Simulation Entrypoint's readiness check uses it, on a thread of its own,
reports whether any privilege is missing, and logs the names.

## API v2's worker stores

Transactional DML for two sets of tables, both owned by `policyengine-api`,
which keeps the SQLModel definitions, Alembic revisions and live schema. This
package never changes a schema.

The models of the Public API's run and result tables are the simulation
service library's (`libs/policyengine-simulation-persistence`: `tables.py`
and `result_tables.py`), which CI compares with the tables the Public API's
chain builds; this package's stores import them, and its sessions come from
that library's `create_unpooled_session_factory`. Its only models of its own are the
comparison path's tables, the mapped classes `ComparisonReport` and
`ComparisonSimulation` in `tables.py`, on `ComparisonBase` in `orm_base.py`.

Every store runs each operation on one ORM `Session` from the factory it is
given, or that `create_worker_session_factory` builds from its URL (`engine.py`).
Opening the session sends `SELECT true`, which makes it check out its
connection. A `SessionOpener` wraps only that step, and the v2 Modal runtime's
opener repeats it after an `OperationalError`, so a retry can't repeat anything
the operation wrote: its statements and COMMIT run after the opener returns,
and their failures are raised without a retry.

The deployment check (`validate_runtime_database`) holds one connection at a
time and repeats a step after a connection failure, up to five attempts, since
each step only reads or rolls back what it wrote. The deployment command gives
it `create_stage12_check_session_factory`, whose one-connection pool lets the
role check, every schema read and the rolled-back writes share one connection,
and ends the process with a failure if the check runs for 15 minutes.

- **The API v2 comparison tables** (`Stage12PersistenceStore`): temporary
  state of the comparison path, removed with it.
- **The Public API's run tables** (`ReportRunStore`): `report_runs`, which
  names its baseline and reform simulation runs and holds the SPM receipts
  and data version, `simulation_runs`, the result tables, the
  two labour supply tables included, and `household_jobs`. As the Modal
  worker role (`policyengine_v2_modal_worker`), the v2 Modal coordinator
  claims and records the report run its call names, each v2 worker claims
  and records the one simulation run its call names, the v2 household
  functions record the household job their call names, and the scheduled
  stuck-run sweep fails the runs and household jobs nothing will finish.
  `InlineHouseholdJobStore` deletes the `household_jobs` rows of households
  given in the request (rows with no `household_id`) that finished before a
  cutoff and whose country and versions are not those of a household
  function in the v2 default's app or in the app of the version before it;
  each deployment from `main` runs it once the v2
  default has moved, with a cutoff ten minutes before it runs.
  `CliffResultStore` adds a simulation run's cliff calculation
  (`cliff_impacts`): a v2 worker whose call names one claims it and records
  the run's cliff gap and share, or its failure, and the sweep fails one
  nothing will finish.
  The coordinator also reads a simulation run's status, year, versions,
  dataset, region, output file, recorded call and failure, so a report run
  can use a run that already succeeded instead of calculating it again, or
  wait for one another call holds. Every statement names the columns it
  reads or writes, so the complete models send no other, and each `UPDATE`
  sets only columns the role may update. Every status write is one `UPDATE` conditional on the
  row's status and, for a call's claim, completion or failure, on its
  recorded Modal call: a call claims a pending or running row that records
  no call or its own, and completes or fails it only while it holds it
  running. A coordinator waiting for a run whose holding call ended without
  an outcome fails it while it still records that call
  (`fail_simulation_run_held_by`); a report run's failure writes none of its
  simulation runs, which other report runs may share. A report run's
  completion sets its own result columns and inserts its result rows in the
  same transaction.
- **Budget windows** (`BudgetWindowStore`): `budget_window_runs`, one row per
  calculation of a budget-window report, whose years are report runs naming
  it and their year. The simulation service creates every year pending and
  starts the first ones; each year's coordinator, when it begins and again
  when its year ends, advances the window. An advance locks the window run's
  row, then fails the window and its waiting years when a year failed, marks
  it succeeded when every year succeeded, or starts the earliest waiting
  years until `BUDGET_WINDOW_MAX_RUNNING_YEARS` (ten) are under way,
  recording each call while the year is still pending with no call. A year's
  coordinator call marks its window running. The stuck-run sweep leaves a
  waiting year to its window, fails the window of a year it fails, and
  settles a window no year advances any more. The Modal worker role and the simulation
  service's role may both advance a window.
- **Household report runs** (`HouseholdReportRunStore`, a `ReportRunStore`):
  one household function call claims a household report run and each of
  its simulation runs, the baseline's and any reform's, records each run's
  household result or failure document in `simulation_runs.household_result`,
  and then marks the report run succeeded or failed. It reads first which
  simulation runs the report run names, to check them against its payload.
  A run another call holds is waited for; if the call stops, it fails only
  the runs it holds.

### Tests of the worker stores

The report run and budget-window tests need a disposable Postgres migrated
by the Public API's v2 chain, with its declared privileges applied. The
`Public API schema` job in `pr.yml` runs them on the database it builds at the
pinned Public API commit, after giving the Modal worker role a login there,
and sets `REPORT_RUN_REQUIRE_DATABASE_TESTS=1`, so a missing database fails
them. Elsewhere they skip unless both URLs are set:

- `REPORT_RUN_TEST_DATABASE_URL`: logs in as `policyengine_v2_modal_worker`;
- `REPORT_RUN_TEST_SEED_DATABASE_URL`: logs in as a role that may insert the
  rows the simulation service would create.

The tests of a run's withheld area codes need the chain at the revision that
adds `withheld_area_codes` (`1e1e3f079f2c`) or later. On an older database
they fail at the completion's insert, which names the missing table; the
other tests don't read that table.

## Tests

```bash
uv sync --extra test
uv run pytest tests/
```

Tests marked `public_api_schema` run in the `Public API schema` jobs; the
rule's proof among them needs no database, and the others need one the
Public API's own v2 migration chain built, with the privileges its manifest
declares granted:
set `PUBLIC_API_SCHEMA_DATABASE_URL` to that database's superuser URL.
`test_service_writes` creates a row in every table the service writes but the
two household run tables as the service's role, `test_household_run_records`
writes those two as that role, and `test_modal_worker_writes` writes the Modal
worker role's
runs and results as that role, each rolling its transaction back; neither
role needs a login there, since the superuser takes each role for the
transaction. The comparison in `test_public_api_schema` also needs
`SIMULATION_TEST_DATABASE_URL`, to build the models' own tables. Without the
variables they skip.

Tests marked `postgres` need a PostgreSQL server: set
`SIMULATION_TEST_DATABASE_URL` to its superuser URL, such as
`postgresql://postgres:password@127.0.0.1:5432/postgres`. Each test creates and
drops its own database. Without the variable they skip; the PR workflow's
`Simulation database` job sets `SIMULATION_REQUIRE_DATABASE_TESTS=1`, so a
missing server fails them there.
