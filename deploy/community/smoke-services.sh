#!/usr/bin/env bash
set -euo pipefail

# Start the services profile from given images and send one request per
# deployable through the gateway. A protected route answers 401 only from the
# service that owns it; any other service would answer 404, and the gateway
# answers 404 or 502 itself when no deployable takes the request.
#
# Usage: smoke-services.sh API_IMAGE WEB_IMAGE

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
REPOSITORY_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd -P)"
[[ $# -eq 2 ]] || { echo "usage: smoke-services.sh API_IMAGE WEB_IMAGE" >&2; exit 2; }

WORKDIR="$(mktemp -d)"
ENV_FILE="$WORKDIR/selfhost.env"
PROJECT="six-smoke-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
# The LaTeX service is built from this checkout under a tag of its own.
LATEX_IMAGE="sixsentences-community-latex:$PROJECT"
compose() {
  COMPOSE_PROJECT_NAME="$PROJECT" SIX_API_IMAGE="$1" SIX_WEB_IMAGE="$2" SIX_LATEX_IMAGE="$LATEX_IMAGE" \
    docker compose --env-file "$ENV_FILE" --file "$REPOSITORY_ROOT/compose.yaml" "${@:3}"
}
cleanup() {
  compose "$API_IMAGE" "$WEB_IMAGE" down --volumes --remove-orphans --timeout 30 >/dev/null 2>&1 || true
  docker image rm "$LATEX_IMAGE" >/dev/null 2>&1 || true
  rm -rf -- "$WORKDIR"
}
API_IMAGE="$1"
WEB_IMAGE="$2"
trap cleanup EXIT

bash "$SCRIPT_DIR/init-env.sh" --local --output "$ENV_FILE" >/dev/null
grep -q '^COMPOSE_PROFILES=services$' "$ENV_FILE"
docker build --quiet --tag "$LATEX_IMAGE" "$REPOSITORY_ROOT/services/latex" >/dev/null
compose "$API_IMAGE" "$WEB_IMAGE" up --no-build --detach --wait --wait-timeout 240 >/dev/null

expect() {
  local expected="$1" method="$2" path="$3" status
  # The local site answers for Host: localhost; Caddy answers other hosts with an
  # empty 200, which would hide a routing failure.
  status="$(curl --silent --output /dev/null --write-out '%{http_code}' \
    --header "Host: localhost" --request "$method" "http://127.0.0.1/api$path")"
  if [[ "$status" != "$expected" ]]; then
    echo "gateway: $method $path answered $status, expected $expected" >&2
    exit 1
  fi
  echo "gateway: $method $path -> $status"
}

expect 200 GET /health/ready
expect 401 GET /auth/me
expect 401 GET /documents
expect 401 GET /runs
expect 401 GET /models
expect 401 GET /writer
expect 401 GET /datasets
expect 401 GET /surveys
expect 404 GET /no-such-route
echo "Every deployable answered its own routes through the gateway."
