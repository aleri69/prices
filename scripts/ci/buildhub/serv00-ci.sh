#!/usr/bin/env bash
# CI-only transport. No credentials or untrusted response bodies are printed.
set -euo pipefail
mode=${1:?preflight, upload or receipt required}
: "${SERV00_UPLOAD_URL:?Missing SERV00_UPLOAD_URL}"
: "${SERV00_UPLOAD_TOKEN:?Missing SERV00_UPLOAD_TOKEN}"
# Accept the historical bare endpoint and the equivalent ?api=upload URL.
parser="$(dirname -- "$0")/serv00-response.py"
base=$(python3 "$parser" endpoint)
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
# Do not follow redirects with credentials. The alternate header is already supported by PHP 4.x.
request() {
  local route=$1; shift
  local rc=0
  code=$(curl --silent --show-error --retry 2 --connect-timeout 20 --max-time 600 \
    --output "$tmp/body" --write-out '%{http_code}' "$@" "${base}?api=${route}") || rc=$?
  if (( rc != 0 )); then printf '%s: transport failed (curl %s, HTTP %s)\n' "$route" "$rc" "${code:-000}" >&2; exit "$rc"; fi
  printf '%s: HTTP %s\n' "$route" "$code"
}
auth=(-H "Authorization: Bearer $SERV00_UPLOAD_TOKEN" -H "X-Upload-Token: $SERV00_UPLOAD_TOKEN")
# Output only a known diagnostic category, not raw server output or secrets.
response_kind() { python3 "$parser" kind "$tmp/body"; }
fail_http() {
  local kind; kind=$(response_kind)
  local rid; rid=$(python3 "$parser" rid "$tmp/body")
  printf '::error::%s failed: HTTP %s (%s), request_id=%s.\n' "$1" "$code" "$kind" "$rid" >&2
  if [[ "$code" == 401 ]]; then
    if [[ "$kind" == ci_ip_denied ]]; then echo 'Runner IP denied. Review the existing CI upload allowlist.' >&2
    elif [[ "$kind" == dashboard_session_required ]]; then echo 'The request reached dashboard authentication rather than the CI API. Check deployed PHP version and endpoint.' >&2
    else echo 'CI authentication was rejected. Check the existing token secret and upload IP allowlist; do not rotate automatically.' >&2; fi
  fi
  case "$code" in 403) echo 'Check repository and IP permissions.' >&2;; 413) echo 'Check effective PHP/hosting limits or chunk support.' >&2;; 422) echo 'Check owner policy, metadata and checksums.' >&2;; 429) echo 'Wait for Retry-After.' >&2;; 507) echo 'Check private storage cap and active reservations.' >&2;; esac
  exit 22
}
case "$mode" in
 preflight)
  request status
  [[ "$code" == 200 ]] || fail_http status
  version=$(python3 "$parser" version "$tmp/body")
  echo "Build Hub server version: $version"
  # GET is intentionally non-mutating; 4.3's receipt handler responds POST required.
  supported=false
  if python3 "$parser" atleast "$version" 4.3.0; then
    request build-receipt "${auth[@]}"
    if [[ "$code" == 405 && "$(response_kind)" == post_required ]]; then supported=true
    elif [[ "$code" == 401 && "$(response_kind)" == dashboard_session_required || "$code" == 404 ]]; then
      echo '::warning::Receipt route unavailable; using compatible artifact uploads with per-upload notifications.'
    else echo "::warning::build-receipt probe returned HTTP $code; continuing normal upload without receipt."; fi
  else echo '::notice::Server predates build receipts; using compatible uploads and per-upload notifications.'; fi
  echo "receipt_supported=$supported" >> "${GITHUB_OUTPUT:?Missing GITHUB_OUTPUT}"
  # Older status responses and mocks need no extra API request.
  if python3 "$parser" atleast "$version" 4.5.1; then echo 'chunk_probe=true' >> "$GITHUB_OUTPUT"; fi
  ;;
 upload)
  file=${2:?File required}; [[ -f "$file" ]] || exit 1
  helper="$(dirname -- "$0")/chunk-upload.py"
  if [[ "${BH_CHUNK_PROBE:-false}" == true && -f "$helper" ]]; then
    chunk_rc=0; python3 "$helper" "$file" --if-needed || chunk_rc=$?
    case "$chunk_rc" in 0) exit 0;; 3|4) :;; *) exit "$chunk_rc";; esac
  fi
  notify=(); if [[ "${RECEIPT_SUPPORTED:-false}" == true ]]; then notify=(--form-string 'notify=receipt'); fi
  sha=$(sha256sum "$file" | cut -d' ' -f1)
  request upload "${auth[@]}" --form-string "sha256=$sha" \
    --form-string "repository=$GITHUB_REPOSITORY" --form-string "branch=$GITHUB_REF_NAME" \
    --form-string "commit=$GITHUB_SHA" --form-string "run_id=$GITHUB_RUN_ID" \
    --form-string "run_attempt=$GITHUB_RUN_ATTEMPT" --form-string "workflow=$GITHUB_WORKFLOW" \
    --form-string "job=$GITHUB_JOB" --form-string "tag=${BH_TAG:-}" --form-string "source=${BH_SOURCE:-github-actions}" "${notify[@]}" -F "file=@$file"
  if [[ "$code" != 200 && "$code" != 201 ]]; then
    kind=$(response_kind)
    if [[ -f "$helper" && ( "$code" == 413 && "$kind" != application_file_limit || "$code" == 400 && ( "$kind" == php_upload_missing || "$kind" == php_post_limit || "$kind" == php_upload_limit ) ) ]]; then
      echo "Direct upload HTTP $code ($kind); checking authenticated chunk protocol."
      chunk_rc=0; python3 "$helper" "$file" || chunk_rc=$?
      case "$chunk_rc" in 0) exit 0;; 4) :;; *) exit "$chunk_rc";; esac
    fi
    fail_http upload
  fi
  python3 "$parser" upload "$tmp/body" "$file"
  ;;
 receipt)
  request build-receipt "${auth[@]}" \
    --form-string "repository=$GITHUB_REPOSITORY" --form-string "run_id=$GITHUB_RUN_ID" \
    --form-string "run_attempt=$GITHUB_RUN_ATTEMPT" --form-string "workflow=$GITHUB_WORKFLOW" \
    --form-string "job=$GITHUB_JOB" --form-string "tag=${BH_TAG:-}" --form-string "branch=$GITHUB_REF_NAME" --form-string "commit=$GITHUB_SHA" \
    --form-string "source=${BH_SOURCE:-github-actions}" --form-string "stages=${BH_STAGES_JSON:-[]}" --form-string "build_status=${BUILD_STATUS:-unknown}" --form-string "publish_status=${PUBLISH_STATUS:-unknown}" --form-string "release_status=${RELEASE_STATUS:-unknown}"
  [[ "$code" == 200 ]] || fail_http build-receipt
  python3 "$parser" receipt "$tmp/body"
  ;;
 *) echo 'Unknown CI operation' >&2; exit 2;;
esac
