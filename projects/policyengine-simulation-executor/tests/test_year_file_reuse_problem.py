"""The reuse check the level handlers apply to a US year file.

``prebuilt_cache.state_datasets.year_file_reuse_problem`` must refuse every year
file that .py's own ``load_datasets`` refuses; otherwise a handler hands a run a
prebuilt file that .py then rejects. From .py 6.21.0, a year file's stamp also
records the source dataset and the package versions it was built from, and .py
refuses a file whose record is missing or names another source or runtime.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fixtures import state_dataset_sources as sources
from policyengine_simulation_executor.prebuilt_cache.state_datasets import (
    year_file_reuse_problem,
)

if TYPE_CHECKING:
    from pathlib import Path

YEAR = 2026
IDENTITY_PROBLEM = "source or runtime identity"


def _year_file_stamped_with(folder: Path, stamp: dict[str, Any]) -> Path:
    from policyengine.tax_benefit_models.us.legacy_inputs import (
        write_year_file_stamp,
    )

    path = sources.write_year_file(folder, year=YEAR, stamp=False)
    write_year_file_stamp(path, stamp)
    return path


def test_a_year_file_with_no_record_of_its_source_and_runtime_is_refused(tmp_path):
    from policyengine.tax_benefit_models.us.legacy_inputs import year_file_stamp

    path = _year_file_stamped_with(tmp_path, year_file_stamp())

    problem = year_file_reuse_problem(path, sources.REGIONAL_DATASET)

    assert problem is not None
    assert IDENTITY_PROBLEM in problem


def test_a_year_file_built_from_another_source_is_refused(tmp_path):
    from policyengine.tax_benefit_models.us.legacy_inputs import year_file_stamp

    stamp = year_file_stamp()
    stamp["identity"] = {
        "source": {
            "kind": "bundle",
            "uri": "hf://policyengine/another-dataset/another.h5@another-revision",
            "sha256": "0" * 64,
        },
        "runtime_packages": {"policyengine": "0.0.0"},
    }
    path = _year_file_stamped_with(tmp_path, stamp)

    problem = year_file_reuse_problem(path, sources.REGIONAL_DATASET)

    assert problem is not None
    assert IDENTITY_PROBLEM in problem


def test_a_year_file_written_as_create_datasets_writes_it_is_reused(tmp_path):
    path = sources.write_year_file(tmp_path, year=YEAR)

    assert year_file_reuse_problem(path, sources.REGIONAL_DATASET) is None
