"""``deserialize_simulation_frames`` on whole files, one entity and chosen columns."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest
from output_file_support import LAYOUT, output_file, output_frames
from pandas.testing import assert_frame_equal
from policyengine_simulation_output_files import deserialize_simulation_frames

# Written by the workers' ``serialize_simulation_frames`` on Python 3.13, with
# UK local authority metadata, from the frames ``_workers_frames`` returns.
WORKERS_FILE = Path(__file__).parent / "data" / "workers-writer.parquet"


def _workers_frames() -> dict[str, pd.DataFrame]:
    return {
        "household": pd.DataFrame(
            {
                "household_id": [1, 2],
                "household_net_income": pd.Series([10.5, 20.5], dtype="float32"),
                "in_poverty": [True, False],
                "region": ["north", "south"],
            }
        ),
        "person": pd.DataFrame(
            {
                "age": [40, 30, 50],
                "household_id": [1, 1, 2],
                "person_id": [1, 2, 3],
                "planned_value": pd.Series([pd.NA] * 3, dtype="Float64"),
            }
        ),
    }


def test_decodes_a_file_the_workers_writer_wrote() -> None:
    frames = deserialize_simulation_frames(WORKERS_FILE.read_bytes())

    assert sorted(frames) == ["household", "person"]
    for entity, expected in _workers_frames().items():
        assert_frame_equal(frames[entity], expected)


def test_decodes_every_entity_with_its_own_columns_and_types() -> None:
    written = output_frames()

    frames = deserialize_simulation_frames(output_file(written))

    # An entity with no rows leaves none to find it by.
    assert sorted(frames) == ["household", "person"]
    assert_frame_equal(frames["household"], written["household"])
    assert_frame_equal(frames["person"], written["person"])


def test_restores_the_row_order_the_file_records() -> None:
    written = output_frames()
    payload = output_file(written, stored_backwards=True)

    assert_frame_equal(
        deserialize_simulation_frames(payload)["person"], written["person"]
    )
    assert_frame_equal(
        deserialize_simulation_frames(payload, entity="person")["person"],
        written["person"],
    )


def test_one_entity_decodes_as_it_does_in_the_whole_file() -> None:
    payload = output_file(output_frames())
    whole = deserialize_simulation_frames(payload)

    for entity in ("household", "person"):
        frames = deserialize_simulation_frames(payload, entity=entity)

        assert list(frames) == [entity]
        assert_frame_equal(frames[entity], whole[entity])


def test_an_asked_entity_with_no_rows_decodes_as_an_empty_table() -> None:
    written = output_frames()

    frames = deserialize_simulation_frames(output_file(written), entity="tax_unit")

    assert list(frames) == ["tax_unit"]
    assert_frame_equal(frames["tax_unit"], written["tax_unit"])


def test_only_the_asked_columns_of_the_asked_entity_decode() -> None:
    payload = output_file(output_frames())
    whole = deserialize_simulation_frames(payload)

    frames = deserialize_simulation_frames(
        payload, entity="household", columns=["region", "household_id"]
    )

    assert list(frames) == ["household"]
    # In the file's column order, whatever order they are asked in.
    assert_frame_equal(
        frames["household"], whole["household"][["household_id", "region"]]
    )


def test_reads_only_the_asked_columns_from_the_file(monkeypatch) -> None:
    payload = output_file(output_frames())
    columns_read = []
    read = pq.ParquetFile.read

    def recording_read(self, *args, **kwargs):
        table = read(self, *args, **kwargs)
        columns_read.append(sorted(table.column_names))
        return table

    monkeypatch.setattr(pq.ParquetFile, "read", recording_read)

    deserialize_simulation_frames(payload, entity="household", columns=["region"])

    assert columns_read == [[LAYOUT.entity_column, LAYOUT.row_order_column, "region"]]


def test_an_asked_column_that_is_null_in_every_row_keeps_its_type() -> None:
    frames = deserialize_simulation_frames(
        output_file(output_frames()), entity="person", columns=["planned_value"]
    )

    assert str(frames["person"]["planned_value"].dtype) == "Float64"
    assert frames["person"]["planned_value"].isna().tolist() == [True, True, True]


def test_asked_columns_without_an_entity_come_from_each_entity_that_has_them() -> None:
    frames = deserialize_simulation_frames(
        output_file(output_frames()), columns=["household_id", "age"]
    )

    assert {entity: list(frame.columns) for entity, frame in frames.items()} == {
        "household": ["household_id"],
        "person": ["age", "household_id"],
    }


def test_a_column_only_an_entity_with_no_rows_has_is_accepted() -> None:
    """Whether a column is refused depends on the file's types, not on its rows."""
    frames = deserialize_simulation_frames(
        output_file(output_frames()), columns=["tax_unit_id"]
    )

    assert {entity: list(frame.columns) for entity, frame in frames.items()} == {
        "household": [],
        "person": [],
    }


def test_refuses_an_entity_the_file_does_not_hold() -> None:
    payload = output_file(output_frames())

    with pytest.raises(ValueError, match="has no entity 'benefit_unit'"):
        deserialize_simulation_frames(payload, entity="benefit_unit")


@pytest.mark.parametrize(
    ("entity", "column"),
    [
        # Another entity's column, which is null in every household row.
        ("household", "age"),
        ("household", "not_calculated"),
        (None, "not_calculated"),
        # The layout's own columns are not the simulation's.
        ("household", LAYOUT.entity_column),
    ],
)
def test_refuses_a_column_the_decoded_entities_do_not_have(entity, column) -> None:
    payload = output_file(output_frames())

    with pytest.raises(ValueError, match=f"has no column {column!r}"):
        deserialize_simulation_frames(
            payload, entity=entity, columns=["household_id", column]
        )


@pytest.mark.parametrize("version", ["2", None])
def test_refuses_another_format_version(version) -> None:
    payload = output_file(
        output_frames(),
        metadata_changes={LAYOUT.schema_version_metadata_key: version},
    )

    with pytest.raises(ValueError, match="unsupported API v2 simulation artifact"):
        deserialize_simulation_frames(payload)


def test_refuses_a_file_without_the_columns_types() -> None:
    payload = output_file(
        output_frames(), metadata_changes={LAYOUT.dtype_metadata_key: None}
    )

    with pytest.raises(ValueError, match="has no dtype metadata"):
        deserialize_simulation_frames(payload)


def test_refuses_types_that_are_not_a_mapping() -> None:
    payload = output_file(
        output_frames(), metadata_changes={LAYOUT.dtype_metadata_key: "[]"}
    )

    with pytest.raises(TypeError, match="dtype metadata is invalid"):
        deserialize_simulation_frames(payload)


@pytest.mark.parametrize(
    "person_types",
    [
        pytest.param({}, id="no entry"),
        pytest.param({"person": ["age"]}, id="entry that is not a mapping"),
    ],
)
def test_refuses_rows_of_an_entity_without_types(person_types) -> None:
    payload = output_file(
        output_frames(),
        metadata_changes={
            LAYOUT.dtype_metadata_key: json.dumps(
                {"household": {"household_id": "int64"}, **person_types}
            )
        },
    )

    with pytest.raises(ValueError, match="no dtype schema for person"):
        deserialize_simulation_frames(payload)
