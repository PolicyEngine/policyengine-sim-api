# PolicyEngine Stage 12 persistence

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
given, or that `create_stage12_session_factory` builds from its URL (`engine.py`).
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

- **The Stage 12 comparison tables** (`Stage12PersistenceStore`): temporary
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

## Tests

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
