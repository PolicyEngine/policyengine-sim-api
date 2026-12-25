A US state or congressional-district report in a year without files prepared
at deployment now reads only that state's households. Each deployment's US
precompute splits the US local-area dataset once into one source file per
state (`state-sources/1/us/<dataset SHA-256>/<STATE>.h5`), and both the
precompute and the workers prepare a state's year file from its own source
file. Before, the worker opened the whole 9.8 GB dataset, which took more
memory than it reserves. The US worker images name the bucket in
`US_STATE_SOURCE_BUCKET`. A missing or altered source file fails the run with
an error that names the state. Results don't change.
