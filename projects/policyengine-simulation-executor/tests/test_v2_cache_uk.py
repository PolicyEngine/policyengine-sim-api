"""The v2 report app's UK cache: its plan, keys, lookups, builds and image inputs.

API v2's report runtime keeps its own copies of the UK files the
run_simulation app's precompute builds: for 2026, 2027 and 2028, the default
(national) dataset's year file and the dense local-area dataset's year file,
and the UK-wide current-law baseline on each. A UK-wide run and a UK-wide
local-area report load the precomputed baseline under a fixed ID; a group of
nations gets a fixed ID with no precomputed file; the four nations,
single-nation local-area runs and reforms keep random IDs.

The inputs are the fixed stand-ins of ``fixtures.v2_cache_uk_inputs``; output
plans come from the installed UK model, as in production. Calls whose
behaviour this change adds go through ``outcome_of``, so before the change a
test fails on its assertion, showing the error the call raised.
"""

from __future__ import annotations

import importlib
import re
import sys
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

import pytest
from fixtures.fake_modal import install_fake_modal
from fixtures.v2_cache_uk_inputs import (
    BUNDLE_MANIFEST_SHA256,
    DATA_PACKAGE_VERSION,
    DEFAULT_DATASET,
    DEFAULT_DATASET_SHA256,
    DEFAULT_DATASET_URI,
    DENSE_DATASET,
    DENSE_DATASET_SHA256,
    DENSE_DATASET_URI,
    DENSE_FOLDER,
    NATIONAL_FOLDER,
    POLICYENGINE_VERSION,
    UK,
    UK_PACKAGE_VERSION,
    install_v2_cache_uk_inputs,
    outcome_of,
)
from policyengine_simulation_contract.run_contracts import (
    BundleProvenance,
    DatasetArtifactMediaType,
    DatasetArtifactReference,
    DatasetPopulationInput,
    DatasetProvenance,
    GeographySelection,
    SimulationExecutionInput,
    SimulationRole,
)
from policyengine_simulation_executor import simulation_runtime
from policyengine_simulation_executor.prebuilt_cache import (
    levels_uk,
    precompute,
    precompute_baselines,
    precompute_planning,
)
from policyengine_simulation_executor.prebuilt_cache import (
    partition as segment_tables,
)
from policyengine_simulation_executor.prebuilt_cache.cache_levels import (
    cache_baseline_levels,
    cache_year_file_levels,
)
from policyengine_simulation_executor.prebuilt_cache.keys import canonical_digest
from policyengine_simulation_executor.prebuilt_cache.levels import (
    DatasetLevel,
    RunScope,
)
from policyengine_simulation_executor.prebuilt_cache.models import PrecomputePlan
from policyengine_simulation_executor.prebuilt_cache.store import PrebuiltCacheStore
from policyengine_simulation_executor.run_execution import (
    simulation as worker_simulation,
)
from policyengine_simulation_executor.run_execution.cached_simulation import (
    qualifying_cache_identity,
)
from policyengine_simulation_executor.run_execution.local_area_datasets import (
    dataset_region,
    local_area_dataset_name,
)
from policyengine_simulation_executor.run_execution.output_planning import (
    plan_simulation_input,
    resolve_simulation_output_plan,
)
from policyengine_simulation_executor.run_execution.segmentation import (
    build_segment_inputs,
    calculate_segment,
)
from policyengine_simulation_executor.run_execution.uk_part_data import (
    require_uk_part_data,
)
from policyengine_simulation_executor.run_execution.worker_inputs import (
    simulation_runtime_params,
)
from policyengine_simulation_executor.spm import normalize_runtime_spm

BUCKET = "bucket-uk"
YEARS = (2026, 2027, 2028)
BASELINE_FILENAME = re.compile(r"^baseline-1-[0-9a-f]{16}\.h5$")
UK_DIGEST_VARIABLE = "PREBUILT_UK_CACHE_MANIFEST_DIGEST"
NATIONS_GROUP = ["country/england", "country/wales"]
# Each dataset a UK-wide run is split on: its kind, and the year file's
# folder. Task 4.3 · 1 split the UK-wide dataset only.
PART_DATASETS = (("default", DEFAULT_DATASET, NATIONAL_FOLDER),)
PART_LEVEL = "region_group"
# The household columns a UK part stores beyond the UK output plan.
UK_PART_COLUMNS = ("equiv_hbai_household_net_income_ahc", "total_wealth")


def _uk_parts(dataset_kind: str) -> list[tuple[str, ...]]:
    """Return the UK's parts on a dataset kind, as the prebuilt cache plans them."""
    return [
        tuple(part) for part in segment_tables.UK_REGION_GROUPS.get(dataset_kind, ())
    ]


def _part_count() -> int:
    """Return how many parts the UK has, on all its split datasets together."""
    return sum(len(_uk_parts(kind)) for kind, _dataset, _folder in PART_DATASETS)


@pytest.fixture(scope="module")
def uk_inputs():
    with pytest.MonkeyPatch.context() as module_patch:
        yield install_v2_cache_uk_inputs(module_patch)


@pytest.fixture(scope="module")
def uk_plan(uk_inputs):
    """Plan the UK cache, or give the error planning raised (before this change)."""
    return outcome_of(lambda: precompute.plan_artifacts_impl(BUCKET, UK))


@pytest.fixture(autouse=True)
def empty_bucket(uk_plan, uk_inputs):
    """Start each test with the empty bucket the module's plan was made against."""
    uk_inputs.cache_bucket.objects.clear()
    uk_inputs.cache_bucket.metadata.clear()


def _planned(uk_plan) -> PrecomputePlan:
    assert isinstance(uk_plan, PrecomputePlan), uk_plan
    return uk_plan


def _uk_simulation(  # noqa: PLR0913  # one keyword per field a request varies
    year: int = 2026,
    *,
    region: str = UK,
    dataset: str = DEFAULT_DATASET,
    role: SimulationRole = SimulationRole.BASELINE,
    policy: dict | None = None,
    region_group: list[str] | None = None,
) -> SimulationExecutionInput:
    """Return a UK simulation as the entry service sends it, before planning."""
    uri, sha, revision = {
        DEFAULT_DATASET: (DEFAULT_DATASET_URI, DEFAULT_DATASET_SHA256, "rev-default"),
        DENSE_DATASET: (DENSE_DATASET_URI, DENSE_DATASET_SHA256, "rev-dense"),
    }[dataset]
    evaluation_id = uuid5(NAMESPACE_URL, f"uk-cache-test:{year}:{region}:{dataset}")
    return SimulationExecutionInput(
        evaluation_id=evaluation_id,
        simulation_execution_id=uuid5(evaluation_id, role.value),
        role=role,
        policy=policy or {},
        population=DatasetPopulationInput(
            artifact=DatasetArtifactReference(
                uri=uri,
                media_type=DatasetArtifactMediaType.HDF5,
                content_sha256=sha,
            )
        ),
        year=year,
        geography=GeographySelection(country=UK, region=region),
        options={} if region_group is None else {"region_group": region_group},
        bundle=BundleProvenance(
            policyengine_version=POLICYENGINE_VERSION,
            country_package_name="policyengine-uk",
            country_package_version=UK_PACKAGE_VERSION,
            dataset=DatasetProvenance(
                identity=dataset,
                uri=uri,
                artifact_revision=revision,
                data_package_name="populace-uk",
                data_package_version=DATA_PACKAGE_VERSION,
            ),
            bundle_manifest_sha256=BUNDLE_MANIFEST_SHA256,
        ),
    )


def _planned_uk_simulation(**request):
    """Plan a UK simulation as a simulation run's worker stores it."""
    simulation = _uk_simulation(**request)
    return plan_simulation_input(simulation, resolve_simulation_output_plan(simulation))


def _worker_run_scope(simulation) -> RunScope:
    """Resolve a run's region and dataset as the v2 worker does."""
    params = simulation_runtime_params(simulation)
    region = simulation_runtime.resolve_region(
        country_module=simulation_runtime._country_module(UK),
        country=UK,
        params=params,
    )
    selection = simulation_runtime._resolve_dataset_selection(
        params,
        region_resolution=dataset_region(region, local_area_dataset_name(simulation)),
    )
    return RunScope(country=UK, year=simulation.year, region=region, dataset=selection)


def _worker_identity(simulation):
    """Return the cache identity the v2 worker gives a planned simulation."""
    return qualifying_cache_identity(
        simulation,
        # The bundle the worker's build reads (fixed by the UK inputs).
        resolved=worker_simulation.load_installed_bundle(),
        run=_worker_run_scope(simulation),
        spm=normalize_runtime_spm(simulation_runtime_params(simulation)),
    )


def _entry(plan: PrecomputePlan, kind: str, year: int, folder: str):
    """Return the year file, or the UK-wide result, planned in ``folder``.

    The parts' results share their year file's folder, so they are left out.
    """
    entries = (
        plan.datasets
        if kind == "dataset"
        else [entry for entry in plan.baselines if entry.level != PART_LEVEL]
    )
    (found,) = [
        entry for entry in entries if entry.year == year and entry.folder == folder
    ]
    return found


class TestUkCacheLevels:
    def test_the_v2_cache_covers_the_same_uk_levels_as_the_run_simulation_app(self):
        both = (DatasetLevel.NATIONAL, DatasetLevel.LOCAL_AREA)
        settings = levels_uk.uk_prebuilt()

        assert cache_year_file_levels(UK) == both
        assert cache_baseline_levels(UK)[:2] == both
        assert settings.year_file_levels == both
        assert settings.baseline_levels == both

    def test_only_the_v2_cache_precomputes_the_uk_parts(self):
        # The run_simulation app's precompute plans its baselines from the
        # handlers' own settings, so it never builds a part's result.
        assert [level.value for level in cache_baseline_levels(UK)] == [
            "national",
            "local_area",
            PART_LEVEL,
        ]
        assert PART_LEVEL not in {
            level.value for level in levels_uk.uk_prebuilt().baseline_levels
        }


class TestUkPlan:
    def test_plans_the_national_and_local_area_year_files_for_each_year(self, uk_plan):
        plan = _planned(uk_plan)

        assert plan.years == YEARS
        assert [(entry.year, entry.folder) for entry in plan.datasets] == [
            (year, folder)
            for year in YEARS
            for folder in (NATIONAL_FOLDER, DENSE_FOLDER)
        ]
        for entry in plan.datasets:
            dataset = (
                DEFAULT_DATASET if entry.folder == NATIONAL_FOLDER else DENSE_DATASET
            )
            assert entry.country == UK
            assert entry.filename == f"{dataset}_year_{entry.year}.h5"
            assert entry.path == f"datasets/uk/{entry.digest}/{entry.filename}"
        assert len({entry.digest for entry in plan.datasets}) == 6
        assert plan.state_datasets == ()

    def test_plans_the_uk_wide_baselines_beside_each_year_file(self, uk_plan):
        plan = _planned(uk_plan)

        assert [
            (entry.year, entry.level, entry.folder)
            for entry in plan.baselines
            if entry.level != PART_LEVEL
        ] == [
            (year, level, folder)
            for year in YEARS
            for level, folder in (
                ("national", NATIONAL_FOLDER),
                ("local_area", DENSE_FOLDER),
            )
        ]
        for entry in plan.baselines:
            if entry.level == PART_LEVEL:
                continue
            assert entry.region_codes == (UK,)
            assert entry.segment_index is None
            assert entry.state_code is None
            assert BASELINE_FILENAME.match(entry.filename), entry.filename
            assert entry.filename == f"{entry.simulation_id}.h5"
            assert entry.path == f"baselines/uk/{entry.digest}/{entry.filename}"
        national = _entry(plan, "baseline", 2026, NATIONAL_FOLDER)
        dense = _entry(plan, "baseline", 2026, DENSE_FOLDER)
        assert national.digest != dense.digest
        # The dense baseline stores the constituency and local-authority
        # columns a local-area report reads.
        assert national.output_plan_sha256 != dense.output_plan_sha256

    def test_expected_uk_contents_need_no_country_model(self, uk_inputs, monkeypatch):
        def no_country_model(country):
            msg = f"the deploying machine loaded the {country} model"
            raise AssertionError(msg)

        monkeypatch.setattr(simulation_runtime, "_country_module", no_country_model)
        monkeypatch.setattr(precompute_planning, "_country_module", no_country_model)

        assert outcome_of(lambda: precompute.expected_cache_contents(UK)) == {
            "years": [2026, 2027, 2028],
            # The UK-wide results on each year file, then each part's.
            "artifact_counts": {"dataset": 6, "baseline": 6 + 3 * _part_count()},
            "state_baselines": False,
        }

    def test_the_uk_manifest_names_its_country(self, uk_inputs, uk_plan):
        plan = _planned(uk_plan)
        store = PrebuiltCacheStore(BUCKET)
        for entry in (*plan.datasets, *plan.baselines):
            uk_inputs.cache_bucket.store(entry.path, entry.path.encode())

        payload = precompute.build_manifest(plan, store).canonical_payload()

        assert payload["schema"] == "manifest-1"
        assert payload["country"] == UK
        assert payload["years"] == list(YEARS)
        assert len(payload["artifacts"]) == 12 + 3 * _part_count()
        assert all(
            artifact["folder"].startswith("prebuilt/uk/")
            for artifact in payload["artifacts"]
        )
        # The parts the cache precomputes, the default dataset's first.
        assert payload["partition_sha256"] == canonical_digest(
            {
                "groups": [
                    list(part)
                    for kind, _dataset, _folder in PART_DATASETS
                    for part in _uk_parts(kind)
                ]
            }
        )


class TestUkKeys:
    def test_a_uk_wide_current_law_baseline_gets_the_planned_id(self, uk_plan):
        planned = _entry(_planned(uk_plan), "baseline", 2026, NATIONAL_FOLDER)

        identity = _worker_identity(_planned_uk_simulation())

        assert identity is not None
        assert identity.simulation_id == planned.simulation_id
        assert identity.store_path == planned.path
        assert identity.payload["scope_key"] is None
        assert identity.payload["region_codes"] == [UK]
        assert identity.payload["country"] == UK
        assert identity.payload["spm"] is None

    def test_a_uk_wide_local_area_baseline_gets_the_planned_id(self, uk_plan):
        planned = _entry(_planned(uk_plan), "baseline", 2026, DENSE_FOLDER)

        identity = _worker_identity(_planned_uk_simulation(dataset=DENSE_DATASET))

        assert identity is not None
        assert identity.simulation_id == planned.simulation_id
        assert identity.store_path == planned.path

    def test_a_group_of_nations_gets_a_fixed_id_but_no_precomputed_file(self, uk_plan):
        plan = _planned(uk_plan)
        simulation = _planned_uk_simulation(region_group=NATIONS_GROUP)
        group_region = _worker_run_scope(simulation).region

        identity = _worker_identity(simulation)

        assert identity is not None
        assert identity.payload["scope_key"] == group_region.scoping_strategy.cache_key
        assert identity.payload["region_codes"] == NATIONS_GROUP
        assert identity.store_path not in {entry.path for entry in plan.baselines}

    @pytest.mark.parametrize(
        "request_fields",
        [
            pytest.param({"region": "country/northern_ireland"}, id="one-nation"),
            pytest.param(
                {"region": "country/scotland", "dataset": DENSE_DATASET},
                id="one-nation-local-area",
            ),
            pytest.param(
                {
                    "role": SimulationRole.REFORM,
                    "policy": {
                        "gov.hmrc.income_tax.rates.uk[0].rate": {
                            "2026-01-01.2100-12-31": 0.21
                        }
                    },
                },
                id="uk-wide-reform",
            ),
        ],
    )
    def test_nations_one_nation_local_area_runs_and_reforms_keep_random_ids(
        self, uk_inputs, request_fields
    ):
        assert _worker_identity(_planned_uk_simulation(**request_fields)) is None


class _StopAfterScopingError(Exception):
    """Raised by a recording calculator once it has the part it was given."""


def _part_simulation(simulation, index: int):
    """Return part ``index`` of ``simulation`` as its part worker calculates it."""
    received = []

    def record(scoped):
        received.append(scoped)
        raise _StopAfterScopingError

    segment = build_segment_inputs(simulation)[index]
    with pytest.raises(_StopAfterScopingError):
        calculate_segment(segment.model_dump(mode="python"), calculator=record)
    (scoped,) = received
    return scoped


def _part_entries(plan: PrecomputePlan):
    return [entry for entry in plan.baselines if entry.level == PART_LEVEL]


class TestUkParts:
    def test_plans_one_current_law_result_per_part_year_and_split_dataset(
        self, uk_plan
    ):
        plan = _planned(uk_plan)
        expected = [
            (year, folder, index, part)
            for year in YEARS
            for kind, _dataset, folder in PART_DATASETS
            for index, part in enumerate(_uk_parts(kind))
        ]

        assert expected, "the UK has no parts"
        part_entries = _part_entries(plan)
        assert [
            (entry.year, entry.folder, entry.segment_index, entry.region_codes)
            for entry in part_entries
        ] == expected
        for entry in part_entries:
            assert entry.country == UK
            assert entry.state_code is None
            assert BASELINE_FILENAME.match(entry.filename), entry.filename
            assert entry.path == f"baselines/uk/{entry.digest}/{entry.filename}"
        assert len({entry.digest for entry in part_entries}) == len(part_entries)
        # The local-area dataset is not split, so none is beside its year file.
        assert {entry.folder for entry in part_entries} == {NATIONAL_FOLDER}
        # Each year's parts follow its UK-wide results.
        assert [entry.level for entry in plan.baselines if entry.year == 2026] == [
            "national",
            "local_area",
            *[PART_LEVEL] * _part_count(),
        ]

    @pytest.mark.parametrize(("dataset_kind", "dataset", "folder"), PART_DATASETS)
    def test_a_uk_part_gets_the_planned_id(
        self, uk_plan, dataset_kind, dataset, folder
    ):
        plan = _planned(uk_plan)
        parts = _uk_parts(dataset_kind)
        assert parts, f"the UK has no parts on its {dataset_kind} dataset"
        last = len(parts) - 1
        planned = {
            entry.segment_index: entry
            for entry in _part_entries(plan)
            if entry.year == 2026 and entry.folder == folder
        }

        for index in (0, last):
            part = _part_simulation(_planned_uk_simulation(dataset=dataset), index)
            identity = _worker_identity(part)

            assert identity is not None, index
            assert identity.simulation_id == planned[index].simulation_id
            assert identity.store_path == planned[index].path
            assert identity.payload["region_codes"] == list(parts[index])

    def test_a_planned_part_result_is_checked_as_a_part(self, uk_inputs):
        # The precompute, and the deployed worker's probe, calculate each
        # part's current-law result as a part, so on data without the UK
        # totals it fails as the part run would.
        planned = precompute_planning.planned_simulation(
            2026,
            DatasetLevel.REGION_GROUP,
            _uk_parts("default")[0],
            country=UK,
            dataset_name=DEFAULT_DATASET,
        )
        without_uk_totals = SimpleNamespace(
            data=SimpleNamespace(entity_data={"household": {"household_id": [1]}})
        )

        with pytest.raises(ValueError, match="no UK total of corporate_sector_wealth"):
            require_uk_part_data(
                planned, without_uk_totals, dataset_name=DEFAULT_DATASET
            )

    def test_a_reforms_part_keeps_a_random_id(self, uk_inputs):
        reform = _planned_uk_simulation(
            role=SimulationRole.REFORM,
            policy={
                "gov.hmrc.income_tax.rates.uk[0].rate": {"2026-01-01.2100-12-31": 0.21}
            },
        )

        assert _worker_identity(_part_simulation(reform, 0)) is None

    def test_a_part_is_computed_beside_the_uk_wide_year_file(
        self, uk_inputs, uk_plan, monkeypatch, tmp_path
    ):
        plan = _planned(uk_plan)
        year_file = _entry(plan, "dataset", 2026, NATIONAL_FOLDER)
        (entry,) = [
            entry
            for entry in _part_entries(plan)
            if entry.year == 2026
            and entry.folder == NATIONAL_FOLDER
            and entry.segment_index == 0
        ]
        uk_inputs.cache_bucket.store(year_file.path, b"UK-wide year file")
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        calculated = []

        def calculate(simulation, **_options):
            calculated.append(simulation)
            folder = tmp_path / NATIONAL_FOLDER
            assert (folder / year_file.filename).read_bytes() == b"UK-wide year file"
            _write_file(folder / entry.filename, b"UK-wide part")
            return SimpleNamespace(cache_outcome="miss", frames={})

        monkeypatch.setattr(worker_simulation, "calculate_simulation_frames", calculate)

        result = outcome_of(lambda: precompute.compute_baseline_impl(BUCKET, entry))

        assert len(calculated) == 1, result
        (simulation,) = calculated
        assert simulation.geography == GeographySelection(country=UK, region=UK)
        assert simulation.options == {"region_group": list(entry.region_codes)}
        assert simulation.policy == {}
        assert simulation.bundle.dataset.identity == DEFAULT_DATASET
        household = {
            plan_entity.entity: plan_entity
            for plan_entity in simulation.output_plan.entities
        }["household"]
        assert set(UK_PART_COLUMNS) <= set(household.additional_variables)
        assert uk_inputs.cache_bucket.objects[entry.path] == b"UK-wide part"


# A made-up partition of the local-area dataset: whether it is split, and
# into which parts, is task 4.3 · 1a's measurement.
MADE_UP_LOCAL_AREA_PARTS = (("constituency/E14001063",), ("constituency/W07000112",))


class TestUkLocalAreaParts:
    """The code a local-area partition would use, with a made-up one."""

    def test_a_local_area_part_is_planned_and_computed_beside_its_year_file(
        self, uk_inputs, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(
            segment_tables.UK_REGION_GROUPS, "local_area", MADE_UP_LOCAL_AREA_PARTS
        )
        plan = _planned(outcome_of(lambda: precompute.plan_artifacts_impl(BUCKET, UK)))
        local_area_entries = [
            entry for entry in _part_entries(plan) if entry.folder == DENSE_FOLDER
        ]
        assert [
            (entry.year, entry.segment_index, entry.region_codes)
            for entry in local_area_entries
        ] == [
            (year, index, part)
            for year in YEARS
            for index, part in enumerate(MADE_UP_LOCAL_AREA_PARTS)
        ]
        # Each year's parts follow its UK-wide results, the UK-wide
        # dataset's parts first.
        assert [
            (entry.level, entry.folder)
            for entry in plan.baselines
            if entry.year == 2026 and entry.level == PART_LEVEL
        ] == [(PART_LEVEL, NATIONAL_FOLDER)] * len(_uk_parts("default")) + [
            (PART_LEVEL, DENSE_FOLDER)
        ] * len(MADE_UP_LOCAL_AREA_PARTS)

        year_file = _entry(plan, "dataset", 2026, DENSE_FOLDER)
        entry = local_area_entries[0]
        uk_inputs.cache_bucket.store(year_file.path, b"dense year file")
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        calculated = []

        def calculate(simulation, **_options):
            calculated.append(simulation)
            folder = tmp_path / DENSE_FOLDER
            assert (folder / year_file.filename).read_bytes() == b"dense year file"
            _write_file(folder / entry.filename, b"dense part")
            return SimpleNamespace(cache_outcome="miss", frames={})

        monkeypatch.setattr(worker_simulation, "calculate_simulation_frames", calculate)

        result = outcome_of(lambda: precompute.compute_baseline_impl(BUCKET, entry))

        assert len(calculated) == 1, result
        (simulation,) = calculated
        assert simulation.options == {"region_group": list(entry.region_codes)}
        assert simulation.bundle.dataset.identity == DENSE_DATASET
        assert uk_inputs.cache_bucket.objects[entry.path] == b"dense part"


class _RecordedCachedSimulation:
    """Stands in for ``CachedSimulation``: records what it was built with."""

    kind = "cached"

    def __init__(self, **keyword_arguments):
        self.arguments = keyword_arguments

    def configure_prebuilt_cache(self, output_plan):
        self.output_plan = output_plan


class TestUkLookup:
    @pytest.mark.parametrize(
        ("dataset", "folder"),
        [
            pytest.param(DEFAULT_DATASET, NATIONAL_FOLDER, id="national"),
            pytest.param(DENSE_DATASET, DENSE_FOLDER, id="local-area"),
        ],
    )
    def test_a_uk_wide_run_is_built_under_the_planned_id(
        self, uk_plan, monkeypatch, dataset, folder
    ):
        planned = _entry(_planned(uk_plan), "baseline", 2026, folder)
        monkeypatch.setattr(
            worker_simulation, "CachedSimulation", _RecordedCachedSimulation
        )
        monkeypatch.setattr(
            worker_simulation,
            "Simulation",
            lambda **arguments: SimpleNamespace(kind="random", arguments=arguments),
        )
        simulation = _planned_uk_simulation(dataset=dataset)
        run = _worker_run_scope(simulation)

        built = worker_simulation.build_cached_simulation(
            simulation_runtime_params(simulation),
            resolved=worker_simulation.ResolvedSimulationInputs(
                country_module=simulation_runtime._country_module(UK),
                region=run.region,
                dataset_selection=run.dataset,
                dataset=object(),
            ),
            policy=None,
            execution=simulation,
        )

        assert built.kind == "cached"
        assert built.arguments["id"] == planned.simulation_id
        assert f"{built.arguments['id']}.h5" == planned.filename


def _write_file(path, payload: bytes = b"year file") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


class TestUkPrecompute:
    def test_the_dense_year_file_is_written_by_the_local_area_handler(
        self, uk_inputs, uk_plan, monkeypatch, tmp_path
    ):
        entry = _entry(_planned(uk_plan), "dataset", 2026, DENSE_FOLDER)
        written = []

        def write_year_files(handler, year, targets, _work_folder):
            written.append(
                (handler.level, year, [target.dataset for target in targets])
            )
            path = tmp_path / "written.h5"
            _write_file(path, b"dense year file")
            return {targets[0]: path}

        monkeypatch.setattr(
            levels_uk.UkLocalAreaHandler, "write_year_files", write_year_files
        )

        result = outcome_of(lambda: precompute.build_dataset_impl(BUCKET, entry))

        assert written == [(DatasetLevel.LOCAL_AREA, 2026, [DENSE_DATASET])], result
        assert uk_inputs.cache_bucket.objects[entry.path] == b"dense year file"

    def test_a_uk_baseline_is_computed_beside_its_own_year_file(
        self, uk_inputs, uk_plan, monkeypatch, tmp_path
    ):
        plan = _planned(uk_plan)
        year_file = _entry(plan, "dataset", 2026, DENSE_FOLDER)
        entry = _entry(plan, "baseline", 2026, DENSE_FOLDER)
        uk_inputs.cache_bucket.store(year_file.path, b"dense year file")
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        calculated = []

        def calculate(simulation, **_options):
            calculated.append(simulation)
            folder = tmp_path / DENSE_FOLDER
            assert (folder / year_file.filename).read_bytes() == b"dense year file"
            _write_file(folder / entry.filename, b"dense baseline")
            return SimpleNamespace(cache_outcome="miss", frames={})

        monkeypatch.setattr(worker_simulation, "calculate_simulation_frames", calculate)

        result = outcome_of(lambda: precompute.compute_baseline_impl(BUCKET, entry))

        assert len(calculated) == 1, result
        (simulation,) = calculated
        assert simulation.geography == GeographySelection(country=UK, region=UK)
        assert "region_group" not in simulation.options
        assert simulation.policy == {}
        assert simulation.bundle.dataset.identity == DENSE_DATASET
        assert uk_inputs.cache_bucket.objects[entry.path] == b"dense baseline"

    def test_the_uk_determinism_check_compares_uk_wide_simulations(
        self, uk_inputs, uk_plan, monkeypatch, tmp_path
    ):
        plan = _planned(uk_plan)
        entry = _entry(plan, "baseline", 2026, NATIONAL_FOLDER)
        uk_inputs.cache_bucket.store(entry.path, b"national baseline")
        monkeypatch.setenv("POLICYENGINE_DATA_FOLDER", str(tmp_path))
        monkeypatch.setattr(precompute_baselines, "_ensure_year_file", lambda *_: None)
        calculated = []

        def calculate(simulation, **_options):
            calculated.append(simulation)
            outcome = "hit" if simulation.role is SimulationRole.BASELINE else None
            return SimpleNamespace(cache_outcome=outcome, frames={})

        monkeypatch.setattr(worker_simulation, "calculate_simulation_frames", calculate)

        verdict = outcome_of(
            lambda: precompute.verify_determinism_impl(BUCKET, plan, entry)
        )

        assert [simulation.role for simulation in calculated] == [
            SimulationRole.BASELINE,
            SimulationRole.REFORM,
        ], verdict
        for simulation in calculated:
            assert simulation.geography == GeographySelection(country=UK, region=UK)
            assert "region_group" not in simulation.options
            assert simulation.policy == {}
            assert simulation.bundle.dataset.identity == DEFAULT_DATASET
        assert verdict.equal is True


class TestUkImage:
    def test_deploy_time_inputs_read_the_uk_digest(
        self, uk_inputs, uk_plan, monkeypatch
    ):
        plan = _planned(uk_plan)
        for entry in (*plan.datasets, *plan.baselines):
            uk_inputs.cache_bucket.store(entry.path, entry.path.encode())
        store = PrebuiltCacheStore(BUCKET)
        payload = precompute.build_manifest(plan, store).canonical_payload()
        digest = store.write_manifest(payload)
        install_fake_modal(monkeypatch)
        sys.modules.pop("src.modal.v2_images", None)
        v2_images = importlib.import_module("src.modal.v2_images")
        monkeypatch.setattr(v2_images, "RESOLVED_BUNDLE", uk_inputs.installed_bundle)
        monkeypatch.setenv("V2_PREBUILT_CACHE_BUCKET", BUCKET)
        monkeypatch.setenv(UK_DIGEST_VARIABLE, digest)
        monkeypatch.setenv("PREBUILT_US_CACHE_MANIFEST_DIGEST", "0" * 64)

        try:
            inputs = outcome_of(lambda: v2_images._deploy_time_cache_inputs(UK))
        finally:
            sys.modules.pop("src.modal.v2_images", None)

        expected_contents = outcome_of(lambda: precompute.expected_cache_contents(UK))
        assert inputs == (BUCKET, payload, expected_contents)
