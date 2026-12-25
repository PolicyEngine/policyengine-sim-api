#!/usr/bin/env bash
# Version and build the simulation output file library.
# Usage: build-simulation-output-files.sh <library-directory>
# Required env vars: VERSION (the version that build-simulation-api-client.sh
# gave the client of the same release).
# The library is built into <library-directory>/dist/.

set -euo pipefail

LIBRARY_DIR="${1:?Library directory required}"
: "${VERSION:?VERSION is required}"

cd "$LIBRARY_DIR"
sed -i.bak "s/^version = .*/version = \"${VERSION}\"/" pyproject.toml
rm pyproject.toml.bak
uv build
