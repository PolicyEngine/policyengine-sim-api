"""Keep database schema ownership outside simulation runtimes.

DDL_PATTERN is shared with sim.boundaries.sqlalchemy-and-alembic-only, which
matches it against the string literals of every source directory; see
database_access_support.py.
"""

from __future__ import annotations

from pathlib import Path

from database_access_support import DDL_PATTERN

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
WORKER_STORES = (
    REPOSITORY_ROOT
    / "libs/policyengine-simulation-persistence/src"
    / "policyengine_simulation_persistence/worker_stores"
)
EXECUTOR_PACKAGE = (
    REPOSITORY_ROOT
    / "projects/policyengine-simulation-executor/src"
    / "policyengine_simulation_executor"
)
EXECUTOR_MODAL = REPOSITORY_ROOT / "projects/policyengine-simulation-executor/src/modal"
# API v2's worker code: the worker stores, the executor's worker packages and
# modules, and the Modal applications that build the prebuilt cache.
WORKER_SOURCES = (
    WORKER_STORES,
    EXECUTOR_PACKAGE / "run_execution",
    EXECUTOR_PACKAGE / "prebuilt_cache",
    EXECUTOR_PACKAGE / "installed_bundle",
    EXECUTOR_PACKAGE / "run_files.py",
    EXECUTOR_PACKAGE / "worker_timeouts.py",
    EXECUTOR_PACKAGE / "worker_validation.py",
    EXECUTOR_MODAL / "prebuilt_cache_image.py",
    EXECUTOR_MODAL / "prebuilt_cache_app.py",
)
RUNTIME_SOURCE_ROOTS = (
    WORKER_STORES,
    REPOSITORY_ROOT / "projects/policyengine-simulation-entry/src",
    REPOSITORY_ROOT / "projects/policyengine-simulation-executor/src",
)


def test_simulation_runtimes_contain_no_schema_ddl() -> None:
    violations: list[str] = []
    for source_root in RUNTIME_SOURCE_ROOTS:
        for path in source_root.rglob("*.py"):
            match = DDL_PATTERN.search(path.read_text(encoding="utf-8"))
            if match is not None:
                violations.append(
                    f"{path.relative_to(REPOSITORY_ROOT)}: {match.group(0)}"
                )

    assert violations == []


def test_rule_proof_no_schema_ddl() -> None:
    """Proof for rule sim.persistence.no-schema-ddl (rules/registry.toml)."""
    fixtures = REPOSITORY_ROOT / "rules/fixtures/sim.persistence.no-schema-ddl"
    bad = (fixtures / "bad_runtime.py").read_text(encoding="utf-8")
    good = (fixtures / "good_runtime.py").read_text(encoding="utf-8")
    assert DDL_PATTERN.search(bad) is not None
    assert DDL_PATTERN.search(good) is None


def test_simulation_repository_has_no_schema_migration_chain() -> None:
    assert not list(REPOSITORY_ROOT.glob("alembic*.ini"))
    assert not list(REPOSITORY_ROOT.rglob("alembic/versions"))
    assert not list(REPOSITORY_ROOT.rglob("migrations/versions"))


def test_worker_code_cannot_create_production_user_associations() -> None:
    forbidden = {
        "user_simulation",
        "user_simulations",
        "user_report",
        "user_reports",
    }

    assert all(source.exists() for source in WORKER_SOURCES)
    for worker_source in WORKER_SOURCES:
        paths = (
            worker_source.rglob("*.py") if worker_source.is_dir() else [worker_source]
        )
        for path in paths:
            source = path.read_text(encoding="utf-8").lower()
            assert not any(name in source for name in forbidden), path
