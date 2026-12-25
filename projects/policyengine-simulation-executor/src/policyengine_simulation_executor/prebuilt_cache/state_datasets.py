"""The year-file reuse checks .py runs, which the level handlers apply.

Preparing a state's year file (``state_sources``) and deciding whether an
image's prebuilt year file is usable (the US level handlers, ``levels_us``)
both ask ``year_file_reuse_problem`` whether .py's ``ensure_datasets`` would
reuse a file or rebuild it. The UK level handlers (``levels_uk``) ask
``uk_year_file_reuse_problem`` the same question of a UK year file.
"""

from __future__ import annotations

import re
from pathlib import Path


def year_file_reuse_problem(path: str | Path, dataset: str) -> str | None:
    """Return why ``ensure_datasets`` would rebuild this year file, or None.

    These are the checks .py's ``ensure_datasets`` and ``load_datasets`` run
    before reusing a year file of ``dataset``: the year-file stamp, its record
    of the source dataset and package versions the file was built from, and
    the renames record; then the legacy SPM record against the profile this
    release expects for the dataset. .py computes the record it expects from
    the dataset and the folder the file is read from, so this does too.

    Computing that record runs .py's US data certification, as
    ``ensure_datasets`` does: its first call in a process fetches the data
    release manifest from Hugging Face, and it raises ``ValueError`` when it
    can't certify the data, as ``ensure_datasets`` would.
    """
    from policyengine.tax_benefit_models.us.datasets import (
        _expected_legacy_spm_profile,
        _year_file_request,
    )
    from policyengine.tax_benefit_models.us.legacy_inputs import (
        year_file_stamp_problem,
    )
    from policyengine.tax_benefit_models.us.legacy_spm.record import (
        year_file_problem,
    )

    _stem, expected_identity = _year_file_request(
        dataset, str(Path(path).parent), allow_local=False
    )
    problem = year_file_stamp_problem(path, identity=expected_identity)
    if problem is not None:
        return problem
    return year_file_problem(path, _expected_legacy_spm_profile(dataset))


def uk_year_file_reuse_problem(path: str | Path, dataset: str) -> str | None:  # noqa: ARG001  # the shared lookup passes every country's check the dataset; .py's UK check needs only the file
    """Return why .py's UK ``ensure_datasets`` would rebuild this year file, or None.

    .py reuses a UK year file only when it records the data year its tables
    were projected from (``_year_file_records_data_year``, from .py 6.20) and
    policyengine-uk's ISA income record for each set of tables it holds
    (``_year_file_missing_isa_income_contracts``, from the release 2.3 · 3
    pins): whether their savings interest includes ISA interest. Without
    either, ``ensure_datasets`` rebuilds the file and ``load_datasets``
    refuses it. The data year is checked first, as .py does, since the ISA
    income check reads it. A missing or unreadable file raises, as in .py.
    """
    from policyengine.tax_benefit_models.uk.datasets import (
        _year_file_missing_isa_income_contracts,
        _year_file_records_data_year,
    )

    year_file = Path(path)
    if not _year_file_records_data_year(year_file):
        return "it records no data year, so .py would rebuild it rather than reuse it"
    missing = _year_file_missing_isa_income_contracts(
        year_file, _uk_year_file_year(year_file)
    )
    if not missing:
        return None
    tables = " or ".join(
        f"its {tables_year} tables ({file_key})"
        for file_key, tables_year in missing.items()
    )
    return (
        f"it has no ISA income record for {tables}, so .py would rebuild it "
        "rather than reuse it"
    )


def _uk_year_file_year(year_file: Path) -> int:
    """Return the year in a UK year file's name, ``<dataset>_year_<year>.h5``.

    .py names the year only in the message about a missing ISA income record
    for the file's own tables; whether a record is missing depends on the
    file's keys alone. A name without a year gives 0.
    """
    match = re.search(r"_year_(\d+)\.h5$", year_file.name)
    return int(match.group(1)) if match else 0
