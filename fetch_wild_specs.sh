#!/bin/bash
# Fetch the third-party public OpenAPI specs this project's tests measure against.
#
# They are not vendored in this repository: they are other projects' published
# artifacts (tens of megabytes), and committing someone else's generated spec
# under our license would be wrong. Downloads only; nothing here is executed.
#
# Usage:  ./fetch_wild_specs.sh          # into ./specs relative to this script
#         SPECS_DIR=/tmp/s ./fetch_wild_specs.sh
#
# What lands where:
#   specs/github.json, specs/stripe.json  <- needed by tests/test_rank.py
#   specs/wild/*.json                     <- the "works on specs it was never
#                                            tuned on" claim in the README
set -u

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
D="${SPECS_DIR:-$HERE/specs}"
mkdir -p "$D/wild" || exit 1

fail=0

get() { # <path> <url> <min-bytes>
  local out="$1" url="$2" min="${3:-1000}"
  if [ -s "$out" ]; then
    echo "skip  $(basename "$out") (cached $(stat -c%s "$out") bytes)"
    return 0
  fi
  local code
  code=$(timeout 180 curl -sSL -o "$out.part" -w "%{http_code}" \
           -A "specpack-fetch/0.1" "$url" 2>/dev/null)
  local size=0
  [ -f "$out.part" ] && size=$(stat -c%s "$out.part")
  if [ "$code" = "200" ] && [ "$size" -ge "$min" ]; then
    mv "$out.part" "$out"
    echo "ok    $(basename "$out")  $size bytes"
  else
    rm -f "$out.part"
    echo "FAIL  $(basename "$out")  http=$code size=$size"
    fail=1
  fi
}

echo "== specs the ranked test measures against =="
# GitHub's published REST description (OpenAPI 3), and Stripe's.
get "$D/github.json" \
    "https://raw.githubusercontent.com/github/rest-api-description/main/descriptions/api.github.com/api.github.com.json" \
    1000000
get "$D/stripe.json" \
    "https://raw.githubusercontent.com/stripe/openapi/master/openapi/spec3.json" \
    1000000

echo "== wild specs: never tuned on =="
get "$D/wild/petstore_v2.json"  "https://petstore.swagger.io/v2/swagger.json"
get "$D/wild/petstore_v3.json"  "https://petstore3.swagger.io/api/v3/openapi.json"
get "$D/wild/httpbin.json"      "https://httpbin.org/spec.json"
get "$D/wild/fakestore.json"    "https://fakestoreapi.com/docs-data"
get "$D/wild/discourse.json"    "https://docs.discourse.org/openapi.json"
get "$D/wild/kubernetes.json" \
    "https://raw.githubusercontent.com/kubernetes/kubernetes/master/api/openapi-spec/swagger.json" \
    500000
get "$D/wild/digitalocean.json" \
    "https://api-engineering.nyc3.digitaloceanspaces.com/spec-ci/DigitalOcean-public.v2.yaml" \
    500000

echo "--- present ---"
ls -la "$D" "$D/wild"
[ "$fail" -eq 0 ] || { echo "some specs did not download; tests needing them will say so"; exit 1; }
