#!/usr/bin/env bash
# Publish the commit that passed CI to the existing Heroku app.
#
# Serialization, so an older queued commit cannot replace a newer release:
#   1. The workflow concurrency group waitwise-production runs one deploy at
#      a time and does not cancel a deploy that is already in progress.
#   2. Before uploading source, this script waits until Heroku has no pending
#      build or release, then reads the current release. The commit is the
#      slug commit when Heroku recorded one, otherwise the build
#      source_blob.version for that slug, otherwise a description of
#      "Deploy <sha>". The same SHA is left in place and smoke-checked. An
#      ancestor of the current commit is not released. A descendant is deployed.
#      Unrelated history fails without an upload.
#
# Migrations run only through the Procfile release command. This script waits
# until the release created for this build reports status succeeded.
# HEROKU_API_KEY is read from the environment and is never printed.

set -euo pipefail
umask 077

API="https://api.heroku.com"
APP="${HEROKU_APP_NAME:-}"
WEB_URL="${WAITWISE_WEB_URL:-}"
workdir=""
HTTP_CODE=""

release_version="none"
release_status="not checked"
decision="not run"
summary_status="not completed"
health_result="not run"
place_result="not run"

die() {
  summary_status="failed: $*"
  echo "$summary_status"
  exit 1
}

sanitize_text() {
  python3 -c '
import os, re, sys
key = os.environ.get("HEROKU_API_KEY", "")
text = sys.stdin.read()
if key:
    text = text.replace(key, "[redacted]")
text = re.sub(r"postgres(?:ql)?(?:\+[A-Za-z0-9]+)?://\S+", "postgresql://[redacted]", text)
text = re.sub(r"amqps?://\S+", "amqp://[redacted]", text)
text = re.sub(r"https://[^/\s]*@", "https://[redacted]@", text)
text = re.sub(r"x-access-token:\S+", "x-access-token:[redacted]", text)
text = re.sub(r"Bearer \S+", "Bearer [redacted]", text)
text = re.sub(r"([?&](?:token|sig|signature|X-Amz-[A-Za-z-]+)=)[^&\s]+", r"\1[redacted]", text)
sys.stdout.write(text)
'
}

write_summary() {
  local dest="${GITHUB_STEP_SUMMARY:-}"
  if [[ -z "$dest" ]]; then
    return 0
  fi
  {
    echo "## Production deploy"
    echo
    printf -- '- Tested commit: `%s`\n' "${GITHUB_SHA:-unknown}"
    printf -- '- Heroku release: %s\n' "$release_version"
    printf -- '- Release status: %s\n' "$release_status"
    printf -- '- Decision: %s\n' "$decision"
    printf -- '- Outcome: %s\n' "$summary_status"
    printf -- '- `GET /healthz`: %s\n' "$health_result"
    printf -- '- `GET /api/v1/places?slug=harbor-and-rye` and `GET /api/v1/places/<id>`: %s\n' "$place_result"
  } >>"$dest"
}

finish() {
  local exit_code=$?
  # Command substitutions inherit this trap on bash 5. Only the main shell
  # should write the summary and remove the temporary directory.
  if [[ "${BASH_SUBSHELL:-0}" -ne 0 ]]; then
    exit "$exit_code"
  fi
  if [[ "$summary_status" == "not completed" && "$exit_code" -ne 0 ]]; then
    summary_status="failed before the release check finished"
  fi
  write_summary
  if [[ -n "$workdir" ]]; then
    rm -rf "$workdir"
  fi
  exit "$exit_code"
}
trap finish EXIT

if [[ -z "${HEROKU_API_KEY:-}" ]]; then
  die "HEROKU_API_KEY is required."
fi
if [[ "$HEROKU_API_KEY" == *'%'* || "$HEROKU_API_KEY" == *'::'* || "$HEROKU_API_KEY" =~ [[:space:]] ]]; then
  die "HEROKU_API_KEY must be a single-line token."
fi
echo "::add-mask::${HEROKU_API_KEY}"

if [[ -z "$APP" ]]; then
  die "HEROKU_APP_NAME is required."
fi
if [[ ! "$APP" =~ ^[a-z][a-z0-9-]{1,28}[a-z0-9]$ ]]; then
  die "HEROKU_APP_NAME is not a Heroku app name."
fi
if [[ -z "$WEB_URL" ]]; then
  die "WAITWISE_WEB_URL is required."
fi
WEB_URL="${WEB_URL%/}"
if [[ "$WEB_URL" == *"@"* || ! "$WEB_URL" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[^[:space:]]*)?$ ]]; then
  die "WAITWISE_WEB_URL must be an https URL without user info."
fi
if [[ -z "${GITHUB_SHA:-}" ]]; then
  die "GITHUB_SHA is required."
fi
GITHUB_SHA="$(printf '%s' "$GITHUB_SHA" | tr '[:upper:]' '[:lower:]')"
if [[ ! "$GITHUB_SHA" =~ ^[0-9a-f]{40}$ ]]; then
  die "GITHUB_SHA is not a full commit SHA."
fi

command -v jq >/dev/null || die "jq is required."
command -v curl >/dev/null || die "curl is required."
command -v python3 >/dev/null || die "python3 is required."
command -v sha256sum >/dev/null || die "sha256sum is required."

head_sha="$(git rev-parse HEAD)"
if [[ "$head_sha" != "$GITHUB_SHA" ]]; then
  die "The checkout is not the tested commit."
fi
if ! git show HEAD:Procfile | grep -qx 'release: alembic upgrade head'; then
  die "Procfile release command is not alembic upgrade head."
fi

workdir="$(mktemp -d)"

set +e
GIT_TERMINAL_PROMPT=0 git fetch --no-tags origin main >"$workdir/fetch.out" 2>"$workdir/fetch.err"
fetch_status=$?
set -e
if [[ "$fetch_status" -ne 0 ]]; then
  echo "git fetch failed (credentials redacted):"
  sanitize_text <"$workdir/fetch.err" | tail -n 20 || true
  die "Could not fetch origin/main, so this job did not create a release."
fi

api() {
  local method="$1"
  local path="$2"
  local outfile="$3"
  local data="${4-}"
  local range="${5-}"
  local args=(
    --silent
    --output "$outfile"
    --write-out "%{http_code}"
    --max-time 60
    --retry 0
    -X "$method"
    -H "Authorization: Bearer ${HEROKU_API_KEY}"
    -H "Accept: application/vnd.heroku+json; version=3"
    -H "Content-Type: application/json"
  )
  if [[ -n "$range" ]]; then
    args+=(-H "Range: ${range}")
  fi
  if [[ -n "$data" ]]; then
    args+=(--data-binary "$data")
  fi
  curl "${args[@]}" "${API}${path}"
}

http_ok() {
  case "$1" in
    200|201|204|206) return 0 ;;
    *) return 1 ;;
  esac
}

call_api() {
  local method="$1"
  local path="$2"
  local outfile="$3"
  local data="${4-}"
  local range="${5-}"
  local status message
  set +e
  HTTP_CODE="$(api "$method" "$path" "$outfile" "$data" "$range")"
  status=$?
  set -e
  if [[ "$status" -ne 0 || -z "$HTTP_CODE" ]]; then
    die "The Heroku API request failed."
  fi
  if ! http_ok "$HTTP_CODE"; then
    message="$(jq -r 'if type == "object" then ((.id // "error") + ": " + (.message // "request failed")) else "request failed" end' "$outfile" 2>/dev/null | sanitize_text || true)"
    die "Heroku API ${method} ${path} returned HTTP ${HTTP_CODE} (${message:-request failed})."
  fi
}

fetch_list() {
  local path="$1"
  local outfile="$2"
  local range="$3"
  local status
  set +e
  HTTP_CODE="$(api GET "$path" "$outfile" "" "$range")"
  status=$?
  set -e
  if [[ "$status" -ne 0 || -z "$HTTP_CODE" ]]; then
    die "The Heroku API request failed."
  fi
  if http_ok "$HTTP_CODE"; then
    return 0
  fi
  call_api GET "$path" "$outfile"
}

is_sha() {
  [[ "$1" =~ ^[0-9a-f]{40}$ ]]
}

refresh_platform_state() {
  fetch_list "/apps/${APP}/builds" "$workdir/builds.json" "id ..; order=desc, max=100"
  fetch_list "/apps/${APP}/releases" "$workdir/releases.json" "version ..; order=desc, max=30"
}

pending_count() {
  jq -s '
    def statuses:
      if type != "array" then
        error("Heroku list was not an array of status records")
      else
        [.[] |
          if (type != "object") or ((.status | type) != "string") then
            error("Heroku list was not an array of status records")
          else .status
          end]
      end;
    (.[0] | statuses) + (.[1] | statuses)
      | map(select(. == "pending"))
      | length
  ' "$workdir/builds.json" "$workdir/releases.json"
}

wait_until_idle() {
  # Production waits up to ten minutes. Verification sets this to 0.
  local deadline=$((SECONDS + ${WAITWISE_DEPLOY_IDLE_SECONDS:-600}))
  local pending
  echo "Waiting until Heroku has no pending build or release."
  while true; do
    refresh_platform_state
    if ! pending="$(pending_count)"; then
      die "The Heroku build or release list had an unexpected shape, so this job did not create a release."
    fi
    if [[ ! "$pending" =~ ^[0-9]+$ ]]; then
      die "The Heroku build or release list had an unexpected shape, so this job did not create a release."
    fi
    if [[ "$pending" == "0" ]]; then
      return 0
    fi
    if (( SECONDS >= deadline )); then
      die "A Heroku build or release is still pending, so this job did not create a release."
    fi
    echo "Heroku still has ${pending} pending build or release record(s)."
    sleep 15
  done
}

resolve_current() {
  local current slug_commit build_version
  current="$(jq -c '[.[] | select(.current == true)][0] // empty' "$workdir/releases.json")"
  if [[ -z "$current" ]]; then
    die "Heroku did not return a current release."
  fi
  CURRENT_VERSION="$(jq -r '.version' <<<"$current")"
  CURRENT_STATUS="$(jq -r '.status // empty' <<<"$current")"
  CURRENT_RELEASE_ID="$(jq -r '.id // empty' <<<"$current")"
  CURRENT_SLUG_ID="$(jq -r '.slug.id // empty' <<<"$current")"
  CURRENT_DESCRIPTION="$(jq -r '.description // empty' <<<"$current")"
  CURRENT_SHA=""
  if [[ -z "$CURRENT_SLUG_ID" ]]; then
    return 0
  fi
  call_api GET "/apps/${APP}/slugs/${CURRENT_SLUG_ID}" "$workdir/slug.json"
  slug_commit="$(jq -r '.commit // empty' "$workdir/slug.json" | tr '[:upper:]' '[:lower:]')"
  if is_sha "$slug_commit"; then
    CURRENT_SHA="$slug_commit"
    return 0
  fi
  build_version="$(jq -r --arg slug "$CURRENT_SLUG_ID" '
    [.[]
      | select(.slug.id == $slug)
      | select((.source_blob.version // "") | test("^[0-9a-fA-F]{40}$"))]
      | sort_by(.created_at)
      | last
      | .source_blob.version // empty
  ' "$workdir/builds.json" | tr '[:upper:]' '[:lower:]')"
  if is_sha "$build_version"; then
    CURRENT_SHA="$build_version"
    return 0
  fi
  if [[ "$CURRENT_DESCRIPTION" =~ ^Deploy[[:space:]]([0-9a-fA-F]{40})$ ]]; then
    CURRENT_SHA="$(printf '%s' "${BASH_REMATCH[1]}" | tr '[:upper:]' '[:lower:]')"
  fi
}

poll_status() {
  local path="$1"
  local outfile="$2"
  local deadline="$3"
  local label="$4"
  local status
  POLLED_STATUS=""
  while (( SECONDS < deadline )); do
    call_api GET "$path" "$outfile"
    status="$(jq -r '.status // empty' "$outfile" 2>/dev/null || true)"
    case "$status" in
      succeeded|successful|failed)
        POLLED_STATUS="$status"
        return 0
        ;;
    esac
    echo "Waiting for the Heroku ${label} (status ${status:-unknown})." >&2
    sleep 15
  done
  return 1
}

smoke_get() {
  local path="$1"
  local dest="$2"
  local attempt status
  HTTP_CODE="000"
  for attempt in 1 2 3 4 5 6; do
    set +e
    HTTP_CODE="$(curl --silent --output "$dest" --write-out "%{http_code}" \
      --connect-timeout 10 --max-time 20 \
      "${WEB_URL}${path}" 2>"$workdir/smoke.err")"
    status=$?
    set -e
    if [[ "$status" -ne 0 || -z "$HTTP_CODE" ]]; then
      HTTP_CODE="000"
    fi
    if [[ "$HTTP_CODE" == "200" ]]; then
      return 0
    fi
    if [[ "$attempt" -lt 6 ]]; then
      sleep 10
    fi
  done
  return 1
}

run_smoke_checks() {
  local place_name
  if smoke_get "/healthz" "$workdir/health.json"; then
    if jq -e '.status == "ok" and (keys == ["status"])' "$workdir/health.json" >/dev/null; then
      health_result="HTTP 200 status=ok"
    else
      health_result="HTTP 200 body did not match status=ok"
      die "GET /healthz did not return status ok."
    fi
  else
    health_result="HTTP ${HTTP_CODE}"
    die "GET /healthz did not return HTTP 200."
  fi

  if ! smoke_get "/api/v1/places?slug=harbor-and-rye" "$workdir/place-list.json"; then
    place_result="HTTP ${HTTP_CODE} slug lookup"
    die "GET /api/v1/places?slug=harbor-and-rye did not return HTTP 200."
  fi
  if ! place_id="$(jq -er '
    if type == "array" and length == 1
      and .[0].slug == "harbor-and-rye"
      and .[0].name == "Harbor & Rye"
      and .[0].is_demo == true
      and (.[0].id | type) == "number"
    then .[0].id
    else empty
    end
  ' "$workdir/place-list.json")"; then
    place_result="HTTP 200 slug lookup did not match Harbor & Rye"
    die "GET /api/v1/places?slug=harbor-and-rye did not match the seeded demo place."
  fi
  if ! [[ "$place_id" =~ ^[0-9]+$ ]]; then
    place_result="HTTP 200 slug lookup returned an unexpected id"
    die "The demo place id was not a number."
  fi
  if ! smoke_get "/api/v1/places/${place_id}" "$workdir/place.json"; then
    place_result="HTTP ${HTTP_CODE} id=${place_id}"
    die "GET /api/v1/places/${place_id} did not return HTTP 200."
  fi
  if ! jq -e --argjson id "$place_id" '
    .id == $id
    and .name == "Harbor & Rye"
    and .slug == "harbor-and-rye"
    and .is_demo == true
    and (.estimate | type == "object")
    and (.forecast | type == "object")
    and (.forecast | has("available") and has("generated_at") and has("recommended_start")
      and has("recommended_end") and has("minutes") and has("sample_count")
      and has("bucket") and has("uses_demo_data") and has("reason") and has("slots"))
  ' "$workdir/place.json" >/dev/null; then
    place_result="HTTP 200 body did not match Harbor & Rye"
    die "GET /api/v1/places/${place_id} did not match the seeded demo place."
  fi
  place_name="$(jq -r '.name' "$workdir/place.json")"
  place_result="HTTP 200 slug=harbor-and-rye id=${place_id} name=${place_name}"
}

wait_until_idle
resolve_current

if [[ -n "$CURRENT_SLUG_ID" && -z "$CURRENT_SHA" ]]; then
  die "The current Heroku release has no commit SHA, so this job did not create a release."
fi
if [[ -n "$CURRENT_SHA" ]] && ! git cat-file -e "${CURRENT_SHA}^{commit}" >/dev/null 2>&1; then
  die "The current Heroku release commit is not in this repository history."
fi

if [[ -z "$CURRENT_SLUG_ID" ]]; then
  decision="deploy: the current release has no slug"
elif [[ "$CURRENT_SHA" == "$GITHUB_SHA" ]]; then
  decision="already current"
elif git merge-base --is-ancestor "$GITHUB_SHA" "$CURRENT_SHA"; then
  decision="skipped: tested commit is older than the current release"
elif git merge-base --is-ancestor "$CURRENT_SHA" "$GITHUB_SHA"; then
  decision="deploy: tested commit is newer than the current release"
else
  die "The tested commit and the current Heroku release are not in the same history."
fi

if [[ "$decision" == "skipped: tested commit is older than the current release" ]]; then
  release_version="v${CURRENT_VERSION}"
  release_status="$CURRENT_STATUS"
  summary_status="skipped so an older commit was not released over ${CURRENT_SHA}"
  echo "Skipped release of ${GITHUB_SHA}; current release ${release_version} is ${CURRENT_SHA}."
  exit 0
fi

if [[ "$decision" == "already current" ]]; then
  release_version="v${CURRENT_VERSION}"
  release_status="$CURRENT_STATUS"
  if [[ "$CURRENT_STATUS" != "succeeded" ]]; then
    die "The current Heroku release for the tested commit is ${CURRENT_STATUS}."
  fi
  echo "Heroku release ${release_version} is already ${GITHUB_SHA}. Running smoke checks."
  run_smoke_checks
  summary_status="succeeded"
  echo "Tested commit ${GITHUB_SHA} release ${release_version} health=${health_result} place=${place_result}"
  exit 0
fi

tarball="$workdir/source.tar.gz"
git archive --format=tar.gz -o "$tarball" HEAD
digest="$(sha256sum "$tarball" | awk '{print $1}')"
checksum="SHA256:${digest}"

call_api POST "/apps/${APP}/sources" "$workdir/source.json" "{}"
get_url="$(jq -r '.source_blob.get_url // empty' "$workdir/source.json")"
put_url="$(jq -r '.source_blob.put_url // empty' "$workdir/source.json")"
if [[ -z "$get_url" || -z "$put_url" ]]; then
  die "Heroku did not return source upload URLs."
fi

set +e
HTTP_CODE="$(curl --silent --output "$workdir/upload-body" --write-out "%{http_code}" \
  --max-time 180 --retry 0 \
  -X PUT -H "Content-Type:" \
  --data-binary @"$tarball" \
  "$put_url" 2>"$workdir/upload.err")"
upload_status=$?
set -e
if [[ "$upload_status" -ne 0 || -z "$HTTP_CODE" ]]; then
  die "The source upload failed."
fi
if ! http_ok "$HTTP_CODE"; then
  die "The source upload returned HTTP ${HTTP_CODE}."
fi

jq -n \
  --arg url "$get_url" \
  --arg sum "$checksum" \
  --arg sha "$GITHUB_SHA" \
  '{source_blob:{url:$url, checksum:$sum, version:$sha, version_description:$sha}}' \
  >"$workdir/build-request.json"
call_api POST "/apps/${APP}/builds" "$workdir/build.json" "@${workdir}/build-request.json"
build_id="$(jq -r '.id // empty' "$workdir/build.json")"
if [[ -z "$build_id" ]]; then
  die "Heroku did not return a build id."
fi
echo "Created Heroku build ${build_id} for ${GITHUB_SHA}."

if ! poll_status "/apps/${APP}/builds/${build_id}" "$workdir/build.json" "$((SECONDS + 900))" "build"; then
  die "Timed out waiting for the Heroku build."
fi
build_status="$POLLED_STATUS"
if [[ "$build_status" == "failed" ]]; then
  echo "Heroku build ${build_id} failed. See that build on Heroku for details."
  die "The Heroku build ${build_id} failed."
fi
if [[ "$build_status" != "succeeded" && "$build_status" != "successful" ]]; then
  die "The Heroku build ended with status ${build_status}."
fi

built_version="$(jq -r '.source_blob.version // empty' "$workdir/build.json" | tr '[:upper:]' '[:lower:]')"
if [[ "$built_version" != "$GITHUB_SHA" ]]; then
  die "The Heroku build version does not match the tested commit."
fi
release_id="$(jq -r '.release.id // empty' "$workdir/build.json")"
build_slug="$(jq -r '.slug.id // empty' "$workdir/build.json")"
if [[ -z "$release_id" ]]; then
  die "The Heroku build did not create a release."
fi

if ! poll_status "/apps/${APP}/releases/${release_id}" "$workdir/release.json" "$((SECONDS + 600))" "release"; then
  die "Timed out waiting for the Heroku release."
fi
release_status="$POLLED_STATUS"
release_version="v$(jq -r '.version' "$workdir/release.json")"
if [[ "$release_status" == "failed" ]]; then
  echo "Heroku release ${release_version} failed. See that release on Heroku for details."
  die "Heroku release ${release_version} failed. The Procfile release command runs alembic upgrade head, and this release stays off the current slot."
fi
if [[ "$release_status" != "succeeded" ]]; then
  die "Heroku release ${release_version} ended with status ${release_status}."
fi

release_slug="$(jq -r '.slug.id // empty' "$workdir/release.json")"
if [[ -n "$build_slug" && -n "$release_slug" && "$build_slug" != "$release_slug" ]]; then
  die "The Heroku release slug does not match the build."
fi
if [[ -n "$release_slug" ]]; then
  call_api GET "/apps/${APP}/slugs/${release_slug}" "$workdir/released-slug.json"
  released_commit="$(jq -r '.commit // empty' "$workdir/released-slug.json" | tr '[:upper:]' '[:lower:]')"
  if [[ -n "$released_commit" && "$released_commit" != "$GITHUB_SHA" ]]; then
    die "The Heroku slug commit does not match the tested commit."
  fi
fi

echo "Heroku release ${release_version} succeeded for ${GITHUB_SHA}. Running smoke checks."
run_smoke_checks
summary_status="succeeded"
echo "Tested commit ${GITHUB_SHA} release ${release_version} health=${health_result} place=${place_result}"
