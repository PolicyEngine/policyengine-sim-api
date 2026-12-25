"""Write small simulation output files in the layout, without the workers' code.

The workers' writer needs Python 3.13 and the contract library, which this
library must not depend on. ``data/workers-writer.parquet`` holds one file that
writer produced.
"""

from __future__ import annotations

import json
from io import BytesIO

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from policyengine_simulation_output_files import SIMULATION_PARQUET_PAYLOAD_CONTRACT

LAYOUT = SIMULATION_PARQUET_PAYLOAD_CONTRACT


def output_frames() -> dict[str, pd.DataFrame]:
    """Return three entities' tables, each in its own row order."""
    return {
        "household": pd.DataFrame(
            {
                "household_id": [1, 2],
                "household_net_income": pd.Series([10.5, 20.5], dtype="float32"),
                "in_poverty": [True, False],
                "region": ["north", None],
            }
        ),
        "person": pd.DataFrame(
            {
                "age": [30, 40, 50],
                "household_id": [1, 1, 2],
                "person_id": [1, 2, 3],
                "planned_value": pd.Series([pd.NA] * 3, dtype="Float64"),
            }
        ),
        "tax_unit": pd.DataFrame({"tax_unit_id": pd.Series([], dtype="int64")}),
    }


def output_file(
    frames: dict[str, pd.DataFrame],
    *,
    metadata_changes: dict[str, str | None] | None = None,
    stored_backwards: bool = False,
) -> bytes:
    """Encode ``frames`` as one file, then change or remove metadata entries.

    With ``stored_backwards``, the file holds its rows from last to first, each
    with the row order it has in its entity's table.
    """
    stacked = pd.concat(
        [
            frame.assign(
                **{
                    LAYOUT.entity_column: entity,
                    LAYOUT.row_order_column: range(len(frame)),
                }
            )
            for entity, frame in sorted(frames.items())
        ],
        ignore_index=True,
        sort=False,
    )
    if stored_backwards:
        stacked = stacked.iloc[::-1]
    table = pa.Table.from_pandas(stacked, preserve_index=False)
    dtypes = {
        entity: {column: str(dtype) for column, dtype in frame.dtypes.items()}
        for entity, frame in frames.items()
    }
    entries: dict[str, str | None] = {
        LAYOUT.schema_version_metadata_key: str(LAYOUT.payload_schema_version),
        LAYOUT.dtype_metadata_key: json.dumps(dtypes),
        **(metadata_changes or {}),
    }
    metadata = dict(table.schema.metadata or {})
    metadata.update(
        {key.encode(): value.encode() for key, value in entries.items() if value}
    )
    buffer = BytesIO()
    pq.write_table(
        table.replace_schema_metadata(metadata),
        buffer,
        compression=LAYOUT.compression,
        version=LAYOUT.parquet_version,
        data_page_version=LAYOUT.data_page_version,
    )
    return buffer.getvalue()
