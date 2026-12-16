#!/usr/bin/env bash
# Build one country's independent Stage 12 cache and export its manifest digest.
# Usage: stage12-cache-precompute.sh <modal-environment> [us|uk]
# Without a country it builds the US cache. Cache files are immutable and
# addressed by identity, so there is no force option: a run computes only
# missing files.

set -euo pipefail

modal_environment="${1:?Modal environment is required}"
cache_country="${2:-}"
: "${V2_PREBUILT_CACHE_BUCKET:?V2_PREBUILT_CACHE_BUCKET is required}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

country_args=()
if [[ -n "${cache_country}" ]]; then
  case "${cache_country}" in
    us | uk) country_args=(--country "${cache_country}") ;;
    *)
      echo "Stage 12 precompute country must be us or uk, not ${cache_country}" >&2
      exit 1
      ;;
  esac
fi

output_file="$(mktemp)"
trap 'rm -f "${output_file}"' EXIT
uv run --frozen modal run --env="${modal_environment}" src/modal/stage12_precompute_app.py ${country_args[@]+"${country_args[@]}"} 2>&1 | tee "${output_file}"
digest_line="$(tr -d '\r' <"${output_file}" | grep '^PREBUILT_US_CACHE_MANIFEST_DIGEST=' | tail -n 1 || true)"
if [[ -z "${digest_line}" ]]; then
  echo "Stage 12 precompute returned no cache manifest digest" >&2
  exit 1
fi
digest="${digest_line#PREBUILT_US_CACHE_MANIFEST_DIGEST=}"
if [[ ! "${digest}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Stage 12 precompute returned an invalid cache manifest digest" >&2
  exit 1
fi
echo "manifest_digest=${digest}" >>"${GITHUB_OUTPUT}"
