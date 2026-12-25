"""Decode a simulation output file into one table per entity."""

from __future__ import annotations

import json
from io import BytesIO
from typing import TYPE_CHECKING

import pyarrow.compute as pc
import pyarrow.parquet as pq

from policyengine_simulation_output_files.layout import (
    SIMULATION_PARQUET_PAYLOAD_CONTRACT,
)

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    import pandas as pd

PARQUET_CONTRACT = SIMULATION_PARQUET_PAYLOAD_CONTRACT


def _entity_dtypes(metadata: Mapping[bytes, bytes]) -> dict[str, dict[str, str]]:
    """Return each entity's columns and their dtypes from the file's metadata."""
    if (
        metadata.get(PARQUET_CONTRACT.schema_version_metadata_key.encode())
        != str(PARQUET_CONTRACT.payload_schema_version).encode()
    ):
        msg = "unsupported API v2 simulation artifact schema"
        raise ValueError(msg)
    raw_dtypes = metadata.get(PARQUET_CONTRACT.dtype_metadata_key.encode())
    if raw_dtypes is None:
        msg = "API v2 simulation artifact has no dtype metadata"
        raise ValueError(msg)
    dtypes = json.loads(raw_dtypes)
    if not isinstance(dtypes, dict):
        msg = "API v2 simulation artifact dtype metadata is invalid"
        raise TypeError(msg)
    # An entity whose entry is not a mapping has no usable dtypes.
    return {
        entity: entity_dtypes
        for entity, entity_dtypes in dtypes.items()
        if isinstance(entity_dtypes, dict)
    }


def _asked_dtypes(
    dtypes: dict[str, dict[str, str]],
    *,
    columns: Collection[str] | None,
    entity: str | None,
) -> dict[str, dict[str, str]]:
    """Return ``dtypes`` for the asked entity and columns only.

    Raises ``ValueError`` when the file doesn't hold one of them.
    """
    if entity is not None:
        if entity not in dtypes:
            msg = f"API v2 simulation artifact has no entity {entity!r}"
            raise ValueError(msg)
        dtypes = {entity: dtypes[entity]}
    if columns is None:
        return dtypes
    held = {column for entity_dtypes in dtypes.values() for column in entity_dtypes}
    for column in columns:
        if column not in held:
            owner = "artifact" if entity is None else f"entity {entity!r}"
            msg = f"API v2 simulation {owner} has no column {column!r}"
            raise ValueError(msg)
    return {
        entity_name: {
            column: dtype
            for column, dtype in entity_dtypes.items()
            if column in columns
        }
        for entity_name, entity_dtypes in dtypes.items()
    }


def deserialize_simulation_frames(
    payload: bytes,
    *,
    columns: Collection[str] | None = None,
    entity: str | None = None,
) -> dict[str, pd.DataFrame]:
    """Decode a simulation payload back into per-entity frames with their source dtypes.

    With ``entity``, only that entity's frame is decoded, with no rows if the
    file holds none. With ``columns``, each decoded frame has only those of the
    named columns its entity has. A frame holds the same rows and values as in a
    decode of the whole file, in the same order. One difference in type is
    possible with ``entity``: whole numbers in an ``object`` or categorical column
    stay integers, where the other entities' rows would make them floats.

    Raises ``ValueError`` for an unsupported schema version, missing dtype
    metadata, an entity the file doesn't hold, or a column that the asked
    entity lacks. Without ``entity``, a column is refused only if every entity
    in the file's metadata lacks it, including those with no rows.
    """
    parquet_file = pq.ParquetFile(BytesIO(payload))
    dtypes = _asked_dtypes(
        _entity_dtypes(parquet_file.schema_arrow.metadata or {}),
        columns=columns,
        entity=entity,
    )
    read_columns = None
    if columns is not None or entity is not None:
        read_columns = [
            PARQUET_CONTRACT.entity_column,
            PARQUET_CONTRACT.row_order_column,
            *sorted({column for held in dtypes.values() for column in held}),
        ]
    table = parquet_file.read(columns=read_columns)
    if entity is not None:
        table = table.filter(pc.field(PARQUET_CONTRACT.entity_column) == entity)
    combined = table.to_pandas()
    entity_names = (
        sorted(combined[PARQUET_CONTRACT.entity_column].unique())
        if entity is None
        else [entity]
    )
    frames: dict[str, pd.DataFrame] = {}
    for entity_name in map(str, entity_names):
        entity_dtypes = dtypes.get(entity_name)
        if entity_dtypes is None:
            msg = f"API v2 simulation artifact has no dtype schema for {entity_name}"
            raise ValueError(msg)
        frame = combined.loc[
            combined[PARQUET_CONTRACT.entity_column] == entity_name
        ].copy()
        frame = frame.sort_values(PARQUET_CONTRACT.row_order_column, kind="stable")
        frame = frame.drop(
            columns=[
                PARQUET_CONTRACT.entity_column,
                PARQUET_CONTRACT.row_order_column,
            ]
        )
        # The dtype metadata is the authoritative per-entity schema. Inferring
        # ownership by dropping all-null columns loses legitimate planned
        # outputs whose values happen to be null for every row.
        frame = frame.reindex(columns=sorted(entity_dtypes)).reset_index(drop=True)
        for column, dtype in entity_dtypes.items():
            if column in frame.columns and str(frame[column].dtype) != dtype:
                frame[column] = frame[column].astype(dtype)
        frames[entity_name] = frame
    return frames
