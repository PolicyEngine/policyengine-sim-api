"""The year-file reuse checks .py runs, which the level handlers apply.

The US level handlers (``levels_us``) write each state's year file and decide
whether an image's prebuilt year file is usable; both ask
``year_file_reuse_problem`` whether .py's ``ensure_datasets`` would reuse a
file or rebuild it. The UK level handlers (``levels_uk``) ask
``uk_year_file_reuse_problem`` the same question of a UK year file.
"""

from __future__ import annotations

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

    .py 6.20 reuses a UK year file only when it records the data year its
    tables were projected from (``_year_file_records_data_year``); without
    it, ``ensure_datasets`` rebuilds the file and ``load_datasets`` refuses
    it. A missing or unreadable file raises, as in .py.
    """
    from policyengine.tax_benefit_models.uk.datasets import (
        _year_file_records_data_year,
    )

    if _year_file_records_data_year(Path(path)):
        return None
    return "it records no data year, so .py would rebuild it rather than reuse it"
