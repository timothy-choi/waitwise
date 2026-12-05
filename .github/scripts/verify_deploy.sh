#!/usr/bin/env bash
# Mocked checks for deploy_production.sh. Curl is replaced on PATH and never
# opens a network connection. Heroku is not contacted.

set -euo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root"

if grep -n 'output_stream_url' .github/scripts/deploy_production.sh; then
  echo "deploy script still references output_stream_url"
  exit 1
fi

sha="$(git rev-parse HEAD)"
parent="$(git rev-parse HEAD^)"
tmp="$(mktemp -d)"
cleanup() {
  rm -rf "$tmp"
}
trap cleanup EXIT

cat >"$tmp/curl" <<'PY'
#!/usr/bin/env python3
import json
import os
import sys
from urllib.parse import parse_qs, urlparse

args = sys.argv[1:]
method = "GET"
output = None
data = None
url = None
i = 0
while i < len(args):
    arg = args[i]
    if arg in ("--silent", "-s", "-S", "--show-error", "--fail", "--location", "--retry"):
        i += 1
        continue
    if arg in (
        "--output",
        "-o",
        "--write-out",
        "-w",
        "--max-time",
        "-m",
        "--retry",
        "--connect-timeout",
        "-X",
        "-H",
        "--data-binary",
        "--data",
        "-d",
    ):
        if i + 1 >= len(args):
            sys.stderr.write("mock curl missing value\n")
            sys.exit(2)
        value = args[i + 1]
        if arg in ("--output", "-o"):
            output = value
        elif arg == "-X":
            method = value
        elif arg in ("--data-binary", "--data", "-d"):
            data = value
        i += 2
        continue
    if arg.startswith("http://") or arg.startswith("https://"):
        url = arg
        i += 1
        continue
    i += 1

if not url:
    sys.stderr.write("mock curl missing url\n")
    sys.exit(2)

parsed = urlparse(url)
host = parsed.hostname or ""
path = parsed.path or ""
with open(os.environ["DEPLOY_MOCK_LOG"], "a", encoding="utf-8") as handle:
    handle.write(f"{method} {host} {path}\n")

scenario = os.environ["DEPLOY_MOCK_SCENARIO"]
tested = os.environ["DEPLOY_MOCK_SHA"]
parent = os.environ["DEPLOY_MOCK_PARENT"]
mock_dir = os.environ["DEPLOY_MOCK_DIR"]
stream = "https://build-output.heroku.com/streams/output-stream-secret"
release_stream = "https://release-output.heroku.com/streams/output-stream-secret"
get_url = "https://sources.example/get?X-Amz-Signature=signed-get-secret"
put_url = "https://sources.example/put?X-Amz-Signature=signed-put-secret"


def emit(code, payload):
    if output is not None:
        if isinstance(payload, (dict, list)):
            raw = json.dumps(payload).encode()
        elif isinstance(payload, bytes):
            raw = payload
        else:
            raw = str(payload).encode()
        with open(output, "wb") as handle:
            handle.write(raw)
    sys.stdout.write(str(code))
    raise SystemExit(0)


def body_bytes():
    if data is None:
        return b""
    if data.startswith("@"):
        with open(data[1:], "rb") as handle:
            return handle.read()
    return data.encode()


def succeeded_builds():
    return [
        {
            "id": "build-old",
            "status": "succeeded",
            "created_at": "2026-12-01T00:00:00Z",
            "slug": {"id": "slug-old"},
            "source_blob": {"version": parent},
        }
    ]


def current_release():
    return {
        "id": "release-old",
        "version": 7,
        "status": "succeeded",
        "current": True,
        "description": "Deploy " + parent,
        "slug": {"id": "slug-old"},
    }


def place():
    return {
        "id": 7,
        "name": "Harbor & Rye",
        "slug": "harbor-and-rye",
        "is_demo": True,
        "estimate": {"minutes": 12, "sample_count": 2, "latest_observed_at": None},
        "forecast": {
            "available": True,
            "generated_at": "2026-12-04T00:00:00+00:00",
            "recommended_start": "2026-12-04T18:00:00+00:00",
            "recommended_end": "2026-12-04T19:00:00+00:00",
            "minutes": 15,
            "sample_count": 4,
            "bucket": "same_weekday",
            "uses_demo_data": True,
            "reason": "ok",
            "slots": [],
        },
    }


if host in ("build-output.heroku.com", "release-output.heroku.com"):
    emit(200, "RAW HEROKU LOG postgres://waitwise:db-secret@db/waitwise")

if scenario == "sanitize" and method == "GET" and path == "/apps/waitwise/builds":
    emit(
        422,
        {
            "id": "invalid",
            "message": (
                "postgres://waitwise:db-secret@db.internal/waitwise "
                "amqp://waitwise:amqp-secret@broker/vhost "
                "amqps://waitwise:amqps-secret@broker/vhost"
            ),
        },
    )

if scenario == "bad-shape" and method == "GET" and path == "/apps/waitwise/builds":
    emit(200, {"message": "not-a-list"})

if method == "GET" and path == "/apps/waitwise/builds":
    if scenario == "pending-build":
        emit(200, [{"id": "build-pending", "status": "pending"}])
    emit(200, succeeded_builds())

if method == "GET" and path == "/apps/waitwise/releases":
    if scenario == "pending-release":
        pending = dict(current_release())
        pending.update({"id": "release-pending", "version": 8, "status": "pending", "current": False})
        emit(200, [current_release(), pending])
    if scenario == "bad-shape":
        emit(200, [current_release()])
    emit(200, [current_release()])

if method == "GET" and path == "/apps/waitwise/slugs/slug-old":
    emit(200, {"id": "slug-old", "commit": parent})

if method == "POST" and path == "/apps/waitwise/sources":
    emit(201, {"source_blob": {"get_url": get_url, "put_url": put_url}})

if method == "PUT" and host == "sources.example":
    uploaded = body_bytes()
    with open(os.path.join(mock_dir, "uploaded.tgz"), "wb") as handle:
        handle.write(uploaded)
    emit(200, b"")

if method == "POST" and path == "/apps/waitwise/builds":
    raw = body_bytes()
    with open(os.path.join(mock_dir, "build-request.json"), "wb") as handle:
        handle.write(raw)
    if scenario == "failed-build":
        emit(
            201,
            {
                "id": "build-123",
                "status": "failed",
                "output_stream_url": stream,
                "source_blob": {"version": "0" * 40},
                "log": "RAW BUILD LOG postgres://waitwise:db-secret@db/waitwise",
            },
        )
    emit(
        201,
        {
            "id": "build-123",
            "status": "succeeded",
            "output_stream_url": stream,
            "source_blob": {"version": tested},
            "release": {"id": "release-9"},
            "slug": {"id": "slug-new"},
        },
    )

if method == "GET" and path == "/apps/waitwise/builds/build-123":
    if scenario == "failed-build":
        emit(
            200,
            {
                "id": "build-123",
                "status": "failed",
                "output_stream_url": stream,
                "source_blob": {"version": "0" * 40},
                "log": "RAW BUILD LOG postgres://waitwise:db-secret@db/waitwise",
            },
        )
    emit(
        200,
        {
            "id": "build-123",
            "status": "succeeded",
            "output_stream_url": stream,
            "source_blob": {"version": tested},
            "release": {"id": "release-9"},
            "slug": {"id": "slug-new"},
        },
    )

if method == "GET" and path == "/apps/waitwise/releases/release-9":
    if scenario == "failed-release":
        emit(
            200,
            {
                "id": "release-9",
                "version": 12,
                "status": "failed",
                "output_stream_url": release_stream,
                "slug": {"id": "slug-new"},
                "log": "RAW RELEASE LOG amqps://waitwise:amqps-secret@broker/vhost",
            },
        )
    emit(
        200,
        {
            "id": "release-9",
            "version": 12,
            "status": "succeeded",
            "output_stream_url": stream,
            "slug": {"id": "slug-new"},
        },
    )

if method == "GET" and path == "/apps/waitwise/slugs/slug-new":
    emit(200, {"id": "slug-new", "commit": tested})

if host == "waitwise.example" and path == "/healthz":
    emit(200, {"status": "ok"})

if host == "waitwise.example" and path == "/api/v1/places":
    slug = (parse_qs(parsed.query).get("slug") or [""])[0]
    if slug == "harbor-and-rye":
        row = place()
        emit(
            200,
            [{
                "id": row["id"],
                "slug": row["slug"],
                "name": row["name"],
                "is_demo": True,
            }],
        )
    emit(200, [])

if host == "waitwise.example" and path == "/api/v1/places/7":
    emit(200, place())

sys.stderr.write(f"unexpected mock request {method} {host} {path}\n")
sys.exit(9)
PY
chmod +x "$tmp/curl"

cat >"$tmp/sha256sum" <<'SH'
#!/bin/bash
exec shasum -a 256 "$@"
SH
chmod +x "$tmp/sha256sum"

CASE_DIR=""
CASE_RC=0

run_case() {
  local name="$1"
  local scenario="$2"
  local idle="${3-}"
  CASE_DIR="$tmp/$name"
  mkdir -p "$CASE_DIR"
  : >"$CASE_DIR/calls.log"
  set +e
  PATH="$tmp:$PATH" \
    HEROKU_API_KEY="local-test-token" \
    HEROKU_APP_NAME="waitwise" \
    WAITWISE_WEB_URL="https://waitwise.example" \
    GITHUB_SHA="$sha" \
    GITHUB_STEP_SUMMARY="$CASE_DIR/summary.md" \
    WAITWISE_DEPLOY_IDLE_SECONDS="$idle" \
    DEPLOY_MOCK_LOG="$CASE_DIR/calls.log" \
    DEPLOY_MOCK_DIR="$CASE_DIR" \
    DEPLOY_MOCK_SCENARIO="$scenario" \
    DEPLOY_MOCK_SHA="$sha" \
    DEPLOY_MOCK_PARENT="$parent" \
    bash .github/scripts/deploy_production.sh >"$CASE_DIR/stdout.txt" 2>"$CASE_DIR/stderr.txt"
  CASE_RC=$?
  set -e
  grep -v '::add-mask::' "$CASE_DIR/stdout.txt" >"$CASE_DIR/stdout-visible.txt" || true
}

fail_case() {
  echo "FAIL $1"
  sed -e 's/local-test-token/[token]/g' -e 's/signed-[a-z-]*secret/[signed]/g' -e 's/output-stream-secret/[stream]/g' \
    "$CASE_DIR/stdout.txt" "$CASE_DIR/stderr.txt" || true
  echo "--- calls ---"
  cat "$CASE_DIR/calls.log" || true
  exit 1
}

assert_absent() {
  local needle="$1"
  local file
  for file in "$CASE_DIR/stdout-visible.txt" "$CASE_DIR/stderr.txt" "$CASE_DIR/summary.md" "$CASE_DIR/calls.log"; do
    if [[ -f "$file" ]] && grep -F -q -- "$needle" "$file"; then
      fail_case "found $needle in $file"
    fi
  done
}

assert_no_upload() {
  if grep -F -q "POST api.heroku.com /apps/waitwise/sources" "$CASE_DIR/calls.log"; then
    fail_case "source creation ran"
  fi
  if grep -F -q "PUT sources.example /put" "$CASE_DIR/calls.log"; then
    fail_case "source upload ran"
  fi
}

assert_no_raw_logs() {
  assert_absent "output-stream-secret"
  assert_absent "signed-get-secret"
  assert_absent "signed-put-secret"
  assert_absent "RAW BUILD LOG"
  assert_absent "RAW RELEASE LOG"
  assert_absent "RAW HEROKU LOG"
  assert_absent "db-secret"
  assert_absent "amqp-secret"
  assert_absent "amqps-secret"
  assert_absent "local-test-token"
  if grep -E -q 'build-output|release-output' "$CASE_DIR/calls.log"; then
    fail_case "raw Heroku log was downloaded"
  fi
}

echo "happy path"
run_case happy happy
if [[ "$CASE_RC" -ne 0 ]]; then
  fail_case "happy path exited $CASE_RC"
fi
python3 - "$CASE_DIR" "$sha" <<'PY'
import json
import subprocess
import sys

case_dir, sha = sys.argv[1], sys.argv[2]
request = json.load(open(case_dir + "/build-request.json", encoding="utf-8"))
blob = request["source_blob"]
if blob["version"] != sha or blob["version_description"] != sha:
    sys.exit("build version is not the tested SHA")
if not blob["url"].startswith("https://sources.example/get?"):
    sys.exit("build was not created from the signed source URL")
if not str(blob.get("checksum", "")).startswith("SHA256:"):
    sys.exit("build request has no checksum")
uploaded = open(case_dir + "/uploaded.tgz", "rb").read()
archived = subprocess.check_output(["git", "archive", "--format=tar.gz", "HEAD"])
if uploaded != archived:
    sys.exit(f"uploaded archive is not HEAD ({len(uploaded)} bytes vs {len(archived)})")
summary = open(case_dir + "/summary.md", encoding="utf-8").read()
for needle in (
    sha,
    "Heroku release: v12",
    "HTTP 200 status=ok",
    "HTTP 200 slug=harbor-and-rye id=7 name=Harbor & Rye",
    "Outcome: succeeded",
):
    if needle not in summary:
        sys.exit("summary missing " + needle)
PY
if ! grep -F -q "POST api.heroku.com /apps/waitwise/sources" "$CASE_DIR/calls.log"; then
  fail_case "happy path did not request app-scoped source URLs"
fi
if grep -E -q '^POST api\.heroku\.com /sources$' "$CASE_DIR/calls.log"; then
  fail_case "happy path used the account source endpoint"
fi
if ! grep -F -q "PUT sources.example /put" "$CASE_DIR/calls.log"; then
  fail_case "happy path did not upload the archive"
fi
if ! grep -F -q "GET api.heroku.com /apps/waitwise/slugs/slug-new" "$CASE_DIR/calls.log"; then
  fail_case "happy path did not read the release slug"
fi
if ! grep -F -q "GET waitwise.example /api/v1/places/7" "$CASE_DIR/calls.log"; then
  fail_case "happy path did not open the place id resolved from the demo slug"
fi
if grep -F -q "GET waitwise.example /api/v1/places/1" "$CASE_DIR/calls.log"; then
  fail_case "happy path assumed Harbor & Rye is database id 1"
fi
assert_no_raw_logs
echo "happy path ok"

echo "pending build"
run_case pending-build pending-build 0
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "pending build exited 0"
fi
if ! grep -F -q "still pending" "$CASE_DIR/stdout.txt"; then
  fail_case "pending build did not report the pending check"
fi
assert_no_upload
assert_no_raw_logs
echo "pending build ok"

echo "pending release"
run_case pending-release pending-release 0
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "pending release exited 0"
fi
if ! grep -F -q "still pending" "$CASE_DIR/stdout.txt"; then
  fail_case "pending release did not report the pending check"
fi
assert_no_upload
assert_no_raw_logs
echo "pending release ok"

echo "unexpected API shape"
run_case bad-shape bad-shape 0
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "unexpected shape exited 0"
fi
if ! grep -F -q "unexpected shape" "$CASE_DIR/stdout.txt"; then
  fail_case "unexpected shape was treated as idle"
fi
assert_no_upload
echo "unexpected API shape ok"

echo "failed build"
run_case failed-build failed-build
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "failed build exited 0"
fi
if ! grep -F -q "Heroku build build-123 failed. See that build on Heroku for details." "$CASE_DIR/stdout.txt"; then
  fail_case "failed build did not name the build"
fi
assert_no_raw_logs
echo "failed build ok"

echo "failed release"
run_case failed-release failed-release
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "failed release exited 0"
fi
if ! grep -F -q "Heroku release v12 failed. See that release on Heroku for details." "$CASE_DIR/stdout.txt"; then
  fail_case "failed release did not name the release"
fi
assert_no_raw_logs
echo "failed release ok"

echo "sanitized API error"
run_case sanitize sanitize 0
if [[ "$CASE_RC" -eq 0 ]]; then
  fail_case "API error exited 0"
fi
visible="$CASE_DIR/stdout-visible.txt"
if ! grep -F -q "postgresql://[redacted]" "$visible"; then
  fail_case "postgres URL was not redacted"
fi
if ! grep -F -q "amqp://[redacted]" "$visible"; then
  fail_case "amqp URL was not redacted"
fi
assert_absent "db-secret"
assert_absent "amqp-secret"
assert_absent "amqps-secret"
assert_no_upload
echo "sanitized API error ok"

echo "VERIFY_OK"
