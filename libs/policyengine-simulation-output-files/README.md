# PolicyEngine simulation output files

The layout and the decoder of the Parquet files in which PolicyEngine's API v2
workers save a simulation's results. The workers read the files with this
library. It is published so that API v1 can read them with it too, and the
layout needs no second copy.

```python
from policyengine_simulation_output_files import deserialize_simulation_frames

# Every entity's table, with the column types it was written with.
frames = deserialize_simulation_frames(payload)

# Only two columns of the household table.
households = deserialize_simulation_frames(
    payload,
    entity="household",
    columns=["household_id", "household_net_income"],
)["household"]
```

`payload` is the file's content as bytes. The library doesn't download files or
check their SHA-256; its caller does.

## The layout

`SIMULATION_PARQUET_PAYLOAD_CONTRACT` holds it. One file holds every entity's
table (`household`, `person` and so on), stacked: the `__entity__` column names
the entity a row belongs to, and `__row_order__` gives the row's place in that
entity's table. A column that an entity doesn't have is null in that entity's
rows. The file's metadata holds the format version and, for each entity, its
columns and their types, which is how the decoder tells a column an entity
doesn't have from one that is null in every row.

The writer, `serialize_simulation_frames`, is in the workers' code
(`projects/policyengine-simulation-executor`,
`policyengine_simulation_executor/run_files.py`) and uses this layout.

## Changing it

- Files are never rewritten, and the workers of each deployed policyengine.py
  version keep the library they were built with. A change that an older decoder
  would misread needs a new `payload_schema_version`.
- The library must install on API v1's Python, from 3.11, and on the workers'
  3.13. It depends only on pandas, pyarrow and pydantic, never on another
  library of this repository, because those need Python 3.13.

## Releases

`.github/workflows/publish-clients.yml` publishes it to PyPI after each release
of the simulation service, at the version `0.<YYYYMMDD>.<run number>` that the
same run gave `policyengine-api-simulation-client`.
