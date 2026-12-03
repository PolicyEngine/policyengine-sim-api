# policyengine-simulation-gateway

The stable Modal gateway for the simulation service: routes simulation
requests to versioned executor apps (`policyengine-simulation-py{X}`) via
the routing state in `modal.Dict`, and serves the public API contract.

## Dataset selection

The economy comparison and budget-window endpoints use the certified dataset
from the selected PolicyEngine.py release. They reject request fields `data`
and `data_version` with HTTP 422, including when either field is null. The
response still reports the dataset and data version used. Use `region` or
`region_group` to select a geographic subset; the worker resolves the
appropriate dataset for that region from its release bundle.

`policyengine_bundle` names the dataset the request's run loads, in the
submission response, the job's status and the budget-window batch. The
routing publisher records, for each country, the dataset each type of region
loads (`region_datasets` in the routing bundle manifest, from the release's
own `region_datasets`). A request whose region type routes to a dataset other
than the default reports that dataset: `dataset` is its URI at its own
revision and `dataset_sha256` is its own digest, left out when the release
records none. In .py 6.20.0 that is the ACS-local dataset for a US
`state/…`, bare state code or `congressional_district/…` region, and the
local-area dataset for a UK `constituency/…` or `local_authority/…` region
and for a `breakdown: "local_areas"` request. `data_version` is the one the
run's result reports: the revision the release records for the dataset, for
a US state or district and a UK local-area breakdown, and the release's data
version for a single UK constituency or local authority, as the worker and
Stage 12 report it (#1161). Every other request (no region, the
country, a UK nation or a `region_group`) reports the default dataset at the
release's data version, and so does every request to an app published before
the routing publisher recorded region datasets.

## Country-version routing

A request that names a country model `version` resolves to the app the
routing state lists for it. When the registry ties that app to exactly one
wrapper bundle and the bundle's manifest states a *different* model version
for the country, the gateway refuses the request with a 400 instead of
routing it.

That is a deliberate change from the pre-canonical gateway, which served
the route and returned a self-contradictory body — `version` from the stale
route, `policyengine_bundle.model_version` from the live manifest. It can
happen without anyone doing anything wrong: publishing only ever *adds*
country routes and overwrites the bundle manifest for the wrapper it
deploys, and nothing prunes the old country route, so re-publishing one
wrapper with an upgraded country model leaves the previous country version
pointing at an app that no longer serves it. Callers pinning an old
`version` (the `policyengine-apis-integ` suite pins one) should move to a
version the current bundle states, or pass `policyengine_version`
explicitly.

A manifest that states *no* model version for the country — entry absent,
or the value absent, non-string, empty or whitespace — contradicts nothing
and still routes.

## Job stage reporting

`GET /jobs/{job_id}` adds optional fields to annual economy jobs, so a
client can show real progress instead of a fixed duration estimate. Clients
that read only `status` see no change.

| Field | Meaning |
|---|---|
| `stage` | `queued`, `loading_data`, `baseline`, `reform`, `simulating` or `outputs`. Running jobs report their current stage; failed jobs report the stage they stopped in; complete jobs omit it. Later versions may add stages, so clients must accept a value they do not know. |
| `progress` | Coarse percent, 0–100, at the start of the current stage, from the job's progress plan (below). It changes only at stage boundaries, stays below 100 while running, and is 100 when complete. |
| `progress_max` | The highest percent a running job reaches before its next stage starts. |
| `submitted_at`, `started_at`, `stage_started_at`, `finished_at` | UTC timestamps. `started_at - submitted_at` is the queue time. |
| `segments` | `{completed, total}` region segments of a segmented US national run, for captions. |
| `stage_durations` | Seconds spent in each stage that has ended. |
| `expected_duration_seconds`, `expected_duration_p90_seconds` | Median and 90th percentile of the duration, from submission to completion, of recent successful production runs of the same kind. Running jobs whose plan was measured only. |
| `stage_expected_seconds` | Median duration of the current stage in the same runs. |
| `estimate_sample_count` | How many runs the expected total durations come from; a stage's median may come from fewer of them. |
| `elapsed_seconds`, `stage_elapsed_seconds` | Seconds since submission and since the current stage started, measured by the server when it answered, on every running job whose stage record was read. A client adds the time since the response arrived instead of comparing its clock with the server's. |

A monolithic run moves through `loading_data`, `baseline`, `reform` and
`outputs`. A segmented US national run computes baseline and reform together
in 20 region segments, so it moves through `loading_data`, `simulating` and
`outputs`.

The `run_simulation` worker writes a stage record to the Modal Dict
`simulation-api-job-progress`, keyed by `job_id`. If Modal runs the same call
again after a preemption, the preempted attempt leaves its record running
rather than finishing it, and the new attempt continues that record and keeps
the reported stage until it reaches a stage at least as far along, so
`progress` never moves backwards, however many times the call is preempted. Budget-window children are ordinary
`run_simulation` calls and write their own records, which
`/budget-window-jobs` does not read yet. The gateway reports
`queued` for a job without a record only when the worker app's bundle
manifest declares `job_progress`; apps deployed before stage reporting never
write a record, so their jobs get no stage fields. A failed read or a
malformed record drops the stage fields; it never changes the status, the
result or the HTTP status code.

### Progress plans

When the gateway submits an annual job, it chooses the job's progress plan
(`policyengine_simulation_contract.job_progress_plan`) and stores it in the
job's metadata (`progress_plan`, never echoed). Every poll of a running job
takes `progress`, `progress_max` and the expected durations from that plan
alone, so every gateway container gives the job the same answer, and a
later update of the runtime estimates never changes a running job.

A plan lists every stage of the job's run type with the percent at which it
starts; `progress_max` is the next stage's start minus one, or 99 for the
last stage. The gateway decides the run type with the executor's own rule
(`should_run_segmented_national` in
`policyengine_simulation_contract.job_run_kind`) and, for a plain US
national request, sends it to the worker as `segmented`. The plan is one of:

- **Measured,** when the runtime estimates table (below) has an estimate
  for the job's own country, region type (`region_type_of`) and run type,
  with a median for every stage of the run type, queue included. Each stage
  starts at the share of typical run time passed before it, summed from the
  stage medians and rounded down; every stage gets at least one point, and
  no stage starts at 100. The plan also carries each stage's median and the
  total's median and 90th percentile.
- **The default for the run type** otherwise: the fixed percents in
  `STAGE_PROGRESS_FLOOR` (`policyengine_simulation_contract.job_progress`),
  with no durations. They come from one week of production telemetry (6–13
  October 2026): queue time is about 39% of a UK national run, while the
  segmented calculation is about 96% of a US national run.

Completed segments do not move `progress`: the regional children finish at
about the same time and California finishes last, so a segment count jumps
late and then waits. For a smooth bar, a client moves its own time-based
estimate between `progress` and `progress_max` and never moves the bar
backwards.

A running job reports no percents when it has no plan (it was submitted
before plans were stored) or when its worker recorded another run type
than its plan's (possible only for a worker built with an older copy of
the rule). It still reports its stage and elapsed times.

### Runtime estimates

The scheduled app `policyengine-simulation-runtime-estimates` stores typical
durations per kind of run once a day in the Modal Dict
`simulation-api-runtime-estimates`
(`policyengine_simulation_contract.runtime_estimates`). The gateway reads it
only when it submits an annual job, at most once every 10 minutes per
container, and keeps it in memory. A table older than three days counts as
missing. A failed or malformed read logs a warning and leaves the container
without a table until its next read; it never fails a submission. Without a
table, new jobs get their run type's default plan.

The worker also adds `job_stage_seconds_<stage>` attributes to its
`run_simulation` operation, so telemetry can split the baseline from the
reform calculation (the reform stage's is `job_stage_seconds_policy_change`,
since the observability library drops keys that contain "reform"), and
`job_queue_seconds`, the time from the gateway's
submission to the job's start. The gateway sends the submission time with
the spawned job as the `_job_submitted_at` parameter, which the worker leaves
out of its logged attributes and removes before the calculation; see
"Annual job queue time" in `docs/engineering/skills/observability.md`.

## UK local-area breakdowns

A UK request to `POST /simulate/economy/comparison` may set
`breakdown: "local_areas"`. The job then computes only the constituency and
local-authority impacts, on the local-area dataset that the policyengine.py
bundle routes those regions to (`microcosm_uk_2024_25_dense` in .py 6.10.0),
filtered to the request's region. Its result is a `LocalAreaBreakdownOutput`
instead of a `SingleYearMacroOutput`:

| Field | Meaning |
|---|---|
| `kind` | Always `local_areas`. |
| `model_version`, `policyengine_version` | The country model and the policyengine.py release that computed it. |
| `dataset`, `data_version` | The local-area dataset's name and release revision. |
| `constituency_impact`, `local_authority_impact` | The published areas of each level. Disclosure control leaves withheld areas out, so a list may be empty; each record carries a `disclosure_tier` (`reported` or `approximate`) and 90% interval bounds. |
| `constituency_withheld_codes`, `local_authority_withheld_codes` | The ONS codes, sorted, of each level's areas that the run estimated but disclosure control did not publish. An area the run never estimated, such as one with no households in the dataset, is in neither list, so an area absent from both the records and this list has no estimate. An empty list means that no area was withheld. Results from older executors don't report them, and a result that doesn't report them leaves both keys out rather than sending null. |

Rules:

- The request must be for the UK, with `region` absent, `uk`,
  `country/england`, `country/scotland`, `country/wales` or
  `country/northern_ireland` (the nations policyengine.py registers). Any
  other region, including a constituency, a local authority, a bare name or
  `country/ni`, and `include_cliffs: true`, `segmented: true` or a
  `region_group`, is refused with 422, and so is any other `breakdown`
  value. `include_cliffs: false`
  is accepted, because the Public API always sends it. Budget-window
  requests do not take the field.
- The gateway sends a breakdown only to a worker app whose routing bundle
  manifest declares `local_area_breakdown: 1`. The routing publisher writes
  it for apps whose bundle routes both UK area region types to one
  local-area release dataset (`regional_release_kind` `local_area`). Any
  other route, including one pinned to an older version and one from the
  legacy version dicts, gets 400 before a job is spawned, and the message
  names the policyengine.py version. Older apps ignore fields
  they do not know, so they would otherwise return a national result.
- On those bundles, a UK-wide or nation-level request without `breakdown`
  computes no area results: `constituency_impact` and
  `local_authority_impact` are null, and the status body omits them.
  Constituency and local-authority requests are unchanged.
- The job reports the usual monolithic stages: `loading_data` while the
  local-area dataset loads, then `baseline`, `reform` and `outputs`.
- The entry starts no Stage 12 comparison for a breakdown request (skip
  reason `unsupported_options`).

## Budget-window batches

`POST /simulate/economy/budget-window` runs one `run_simulation` request per
year of the window. Each year splits by region group under the rule a
single-year request follows (`should_run_segmented_national`): a plain US
nationwide macro year runs one segment per region group on the segment
worker pool. Every other year runs in one container: any region other than
the whole US (a state, district or place), the UK, a non-macro `scope`,
`segmented: false`, and labour-supply responses in the reform or the
baseline. A budget-window request refuses `include_cliffs: true` with 422.

When the years split, the batch record's `max_parallel` holds at most 4
(`max_running_years`), because every running year uses one segment-pool
container per region group, and single-year nationwide reports share that
pool. The record's `request_payload` keeps the number the request asked for.
A window whose years do not split runs as many years at once as it asked for.

## Image dependencies

The Modal image installs with `uv_sync(frozen=True)` from this project's
`uv.lock`, so the image environment is exactly what CI unit tests run
against — packages can only change through a relock (see issue #602 for
what fresh build-time resolution caused). Local packages (this package,
the contract/observability libs, policyengine-fastapi) are dev-group path
dependencies and ship into the image as mounted source; the image build
passes `--no-default-groups` so the dev group never installs in Modal's
build context.

## Common tasks

```bash
uv sync --extra test && uv run pytest          # unit tests (parity env)
uv run modal deploy --env=staging src/policyengine_simulation_gateway/app.py
uv run modal run --env=staging src/policyengine_simulation_gateway/smoke_app.py  # in-image import smoke
uv run python -m policyengine_simulation_gateway.generate_openapi
../../scripts/generate-clients.sh              # regen client for apis-integ
```

PRs touching image inputs run the smoke automatically
(`.github/workflows/pr-image-smoke.yml`).

The generated client package name stays `policyengine_api_simulation_client`
(external consumers depend on it; see `openapi-python-client.yaml`).
