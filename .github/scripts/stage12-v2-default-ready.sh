#!/usr/bin/env bash
# Require the job that moves the Stage 12 v2 default after the checks to have
# succeeded: each deployment moves it.
# Required env var: DEFAULT_RESULT (the publish_stage12_v2_default job result).

set -euo pipefail

test "${DEFAULT_RESULT}" = "success"
