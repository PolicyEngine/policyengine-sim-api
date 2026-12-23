"""A precomputed US baseline asks for exactly the columns a report's baseline asks for.

From .py 6.21.0, a saved US output records a hash of the output columns its run
asked for (``_output_cache_identity``), and ``Simulation.ensure()`` reuses the
file only for a run that asks for the same list, in the same order. A report
whose current-law baseline asked for any other list would run the baseline
again instead of loading the precomputed one. The precompute adds its columns
with ``_prepare_us_baseline_outputs``; a report's baseline gets them from
.py's ``economic_impact_analysis`` just before it first calls ``ensure()``.
"""

from __future__ import annotations

import pytest
from policyengine.core import Simulation
from policyengine_simulation_executor.prebuilt_cache.levels_us import (
    _prepare_us_baseline_outputs,
)
from policyengine_simulation_executor.simulation_output_budget import US_TAX_TERMS


class _StoppedBeforeCalculatingError(Exception):
    """Raised in place of ``ensure()`` once the requested columns are recorded."""


@pytest.fixture(scope="module")
def us_model():
    from policyengine.tax_benefit_models import us as us_module

    return us_module.model


def _bare_simulation(model, simulation_id: str) -> Simulation:
    return Simulation.model_construct(
        id=simulation_id,
        dataset=None,
        tax_benefit_model_version=model,
        policy=None,
        dynamic=None,
        scoping_strategy=None,
        extra_variables={},
        output_dataset=None,
    )


def _columns_a_report_baseline_asks_for(model, monkeypatch) -> dict[str, list[str]]:
    from policyengine.tax_benefit_models import us as us_module

    requested: dict[str, dict[str, list[str]]] = {}

    def record_columns_and_stop(simulation):
        requested[simulation.id] = model.resolve_entity_variables(simulation)
        raise _StoppedBeforeCalculatingError

    monkeypatch.setattr(Simulation, "ensure", record_columns_and_stop)
    baseline = _bare_simulation(model, "report-baseline")
    reform = _bare_simulation(model, "report-reform")
    with pytest.raises(_StoppedBeforeCalculatingError):
        us_module.economic_impact_analysis(baseline, reform)
    return requested["report-baseline"]


def test_a_precomputed_baseline_asks_for_the_columns_a_report_baseline_asks_for(
    us_model, monkeypatch
):
    precomputed = _bare_simulation(us_model, "precomputed-baseline")
    _prepare_us_baseline_outputs(precomputed)

    report_columns = _columns_a_report_baseline_asks_for(us_model, monkeypatch)

    assert us_model.resolve_entity_variables(precomputed) == report_columns


def test_a_precomputed_baseline_holds_every_term_of_the_us_tax_figure(us_model):
    precomputed = _bare_simulation(us_model, "precomputed-baseline")
    _prepare_us_baseline_outputs(precomputed)

    columns = us_model.resolve_entity_variables(precomputed)

    for entity, variable in US_TAX_TERMS:
        assert variable in columns[entity]
