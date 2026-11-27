"""Modal Dict storage for the runtime estimate table, one entry per environment."""

from __future__ import annotations

import modal

from policyengine_simulation_contract.runtime_estimates import (
    RUNTIME_ESTIMATE_TABLE_KEY,
    RUNTIME_ESTIMATES_DICT_NAME,
    RuntimeEstimateTable,
)


def _runtime_estimates_store() -> modal.Dict:
    return modal.Dict.from_name(RUNTIME_ESTIMATES_DICT_NAME, create_if_missing=True)


def get_runtime_estimate_table() -> RuntimeEstimateTable | None:
    """Return the stored table, or None if none has been stored.

    The table is returned whatever its age: a reader that keeps it for a
    while checks ``is_current`` each time it uses it. Raise
    pydantic.ValidationError if the stored entry is not a valid table, such
    as one of another schema version.
    """
    payload = _runtime_estimates_store().get(RUNTIME_ESTIMATE_TABLE_KEY)
    if payload is None:
        return None
    return RuntimeEstimateTable.model_validate(payload)


def put_runtime_estimate_table(table: RuntimeEstimateTable) -> None:
    """Store ``table``, replacing the one stored before in a single write."""
    _runtime_estimates_store()[RUNTIME_ESTIMATE_TABLE_KEY] = table.model_dump(
        mode="json"
    )
