"""Whether .py already holds a simulation's output before ``ensure()`` runs.

The executor's cached-simulation classes (``baseline_artifacts`` for API v1,
``stage12_runtime.cached_simulation`` for API v2) report each baseline as a
hit, an incomplete stored output or a miss. From .py 6.21.0,
``Simulation.ensure()`` itself refuses a cached or saved US output recorded for
a run with other inputs, reforms, scope, output columns or package versions,
and runs the model. The classes then see only that the model ran; checking
beforehand whether anything was stored tells a refused output from a missing
one.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from policyengine.core import Simulation

logger = logging.getLogger(__name__)


def has_stored_output(simulation: Simulation) -> bool:
    """Return whether .py holds an output for ``simulation`` where ``ensure()`` looks.

    Looks in .py's in-process cache under the simulation's storage ID, then
    for the saved file ``<storage ID>.h5`` beside its input dataset. The
    answer only labels an outcome, so a failed lookup returns False with a
    warning rather than failing the request.
    """
    try:
        from policyengine.core.simulation import (  # noqa: PLC0415  # resolved per call so tests can patch policyengine's simulation cache
            _cache,
        )
        from policyengine.tax_benefit_models.common.model_version import (
            output_dataset_filepath,
        )

        storage_id = getattr(simulation, "storage_id", simulation.id)
        if _cache.get(storage_id) is not None:
            return True
        return output_dataset_filepath(simulation).is_file()
    except Exception:  # noqa: BLE001  # labelling an outcome must never fail the request; it is logged
        logger.warning(
            "Could not check whether simulation %s has a stored output",
            simulation.id,
            exc_info=True,
        )
        return False
