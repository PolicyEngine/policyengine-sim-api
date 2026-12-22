#!/usr/bin/env bash
# Record the stable Cloud Run service's URL and the revision serving all of
# its traffic, before the rollback changes anything.
# Required env vars: SERVICE, PROJECT_ID, REGION, and the runner's
# GITHUB_OUTPUT. Optional: ENTRYPOINT_REVISION, the revision the rollback will
# route traffic to. gcloud uses the job's Google credentials.
# Outputs: url and revision in GITHUB_OUTPUT.
#
# Fails, so that the rollback stops, when gcloud can't read the service, when
# the service has no URL, or when ENTRYPOINT_REVISION is set and no single
# revision serves all traffic: moving traffic needs the revision it replaces.
# Without ENTRYPOINT_REVISION, the revision is then recorded as empty.

set -euo pipefail

fail() {
  printf 'Rollback stopped before any change: %s\n' "$1" >&2
  exit 1
}

service_json="$(gcloud run services describe "${SERVICE}" \
  --project "${PROJECT_ID}" --region "${REGION}" --format=json)"
url="$(jq -r '.status.url // empty' <<<"${service_json}")"
[[ -n "${url}" ]] || fail "${SERVICE} has no URL"
revision="$(jq -r '
  [.status.traffic[]? | select((.percent // 0) == 100) | .revisionName // empty]
  | if length == 1 then .[0] else empty end
' <<<"${service_json}")"
if [[ -z "${revision}" && -n "${ENTRYPOINT_REVISION:-}" ]]; then
  fail "${SERVICE} has no single revision serving all of its traffic"
fi
{
  echo "url=${url}"
  echo "revision=${revision}"
} >> "$GITHUB_OUTPUT"
