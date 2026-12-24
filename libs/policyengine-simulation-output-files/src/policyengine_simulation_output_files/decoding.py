"""Decode a simulation output file into one table per entity."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

    import pandas as pd


def deserialize_simulation_frames(
    payload: bytes,  # noqa: ARG001  # the decoder moves here in the next commit
    *,
    columns: Collection[str] | None = None,  # noqa: ARG001
    entity: str | None = None,  # noqa: ARG001
) -> dict[str, pd.DataFrame]:
    """Return no frames yet: the decoder moves here in the next commit."""
    return {}
