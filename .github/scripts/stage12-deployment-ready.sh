#!/usr/bin/env bash
# Require every Stage 12 v2 job to have succeeded: each deployment configures,
# deploys and publishes API v2's workers.
# Required env vars: CONFIGURATION_RESULT, DEPLOYMENT_RESULT,
# PUBLICATION_RESULT (GitHub job results).
set -euo pipefail
test "${CONFIGURATION_RESULT}" = "success"
test "${DEPLOYMENT_RESULT}" = "success"
test "${PUBLICATION_RESULT}" = "success"
