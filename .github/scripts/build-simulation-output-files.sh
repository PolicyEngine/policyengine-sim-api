#!/usr/bin/env bash
# Version and build the simulation output file library.
# Usage: build-simulation-output-files.sh <library-directory>
# Required env vars: RUN_NUMBER (the workflow run number).
# The library is versioned 0.<YYYYMMDD>.<RUN_NUMBER>, as
# build-simulation-api-client.sh versions the client, and built into
# <library-directory>/dist/.

set -euo pipefail

LIBRARY_DIR="${1:?Library directory required}"
: "${RUN_NUMBER:?RUN_NUMBER is required}"

cd "$LIBRARY_DIR"
NEW_VERSION="0.$(date +%Y%m%d).${RUN_NUMBER}"
sed -i.bak "s/^version = .*/version = \"${NEW_VERSION}\"/" pyproject.toml
rm pyproject.toml.bak
uv build
