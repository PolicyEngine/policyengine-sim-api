#!/usr/bin/env bash
# Start the deployed v2 simulation worker classes' containers, so Modal takes
# their memory snapshots before the first report: six calls of
# describe_container_start on each class, all at once, each holding its
# container for 300 seconds. Fails when a call fails, doesn't answer within
# 3,600 seconds (the classes' shortest time limit, the part classes'),
# answers in another form, or names another .py version.
# Usage: take-v2-worker-snapshots.sh <modal-environment> <v2-application-name>
# Run from projects/policyengine-simulation-executor.
# Required env vars: MODAL_TOKEN_ID, MODAL_TOKEN_SECRET (read by the Modal client).

set -euo pipefail

MODAL_ENV="${1:?Modal environment required}"
APPLICATION_NAME="${2:?v2 application name required}"

uv run --frozen python -m src.modal.utils.take_v2_worker_snapshots \
  --environment "${MODAL_ENV}" \
  --application-name "${APPLICATION_NAME}"
