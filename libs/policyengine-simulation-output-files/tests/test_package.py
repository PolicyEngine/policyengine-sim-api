"""What API v1 relies on to install the library beside its own dependencies."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from policyengine_simulation_output_files import (
    SIMULATION_PARQUET_PAYLOAD_CONTRACT,
    SimulationParquetPayloadContract,
)
from pydantic import ValidationError

PROJECT = tomllib.loads(
    (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
)["project"]


def test_needs_only_pandas_pyarrow_and_pydantic() -> None:
    names = {
        re.split(r"[^A-Za-z0-9_.-]", requirement, maxsplit=1)[0]
        for requirement in PROJECT["dependencies"]
    }

    assert names == {"pandas", "pyarrow", "pydantic"}


def test_installs_from_api_v1s_oldest_python() -> None:
    assert PROJECT["requires-python"] == ">=3.11"


def test_the_layout_names_the_uk_local_authority_metadata() -> None:
    assert (
        SIMULATION_PARQUET_PAYLOAD_CONTRACT.uk_local_authority_metadata_key
        == "policyengine.stage12.uk_local_authority_metadata"
    )


def test_the_layout_cannot_be_changed_or_extended() -> None:
    with pytest.raises(ValidationError, match="frozen"):
        SIMULATION_PARQUET_PAYLOAD_CONTRACT.compression = "gzip"
    with pytest.raises(ValidationError, match="extra_forbidden"):
        SimulationParquetPayloadContract.model_validate({"checksum": "sha256"})
