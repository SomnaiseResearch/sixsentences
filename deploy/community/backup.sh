#!/usr/bin/env bash
set -euo pipefail

if [[ $# -gt 1 ]]; then
  echo "Usage: backup.sh [ENV_FILE]" >&2
  exit 2
fi
if [[ $# -eq 1 && -z "$1" ]]; then
  echo "Environment file argument must not be empty." >&2
  exit 2
fi

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)"
REPOSITORY_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd -P)"
COMPOSE_FILE="$REPOSITORY_ROOT/compose.yaml"
ENV_FILE="${1:-${SIX_SELFHOST_ENV_FILE:-$REPOSITORY_ROOT/.env.selfhost}}"

"$SCRIPT_DIR/preflight.sh" "$ENV_FILE"

env_value() {
  local key="$1"
  awk -v key="$key" 'index($0, key "=") == 1 { print substr($0, length(key) + 2); exit }' \
    "$ENV_FILE" | tr -d '\r'
}

BACKUP_ROOT="$(env_value SIX_BACKUP_DIR)"
[[ "$BACKUP_ROOT" == /* ]] || {
  echo "Backup directory must be an absolute path." >&2
  exit 1
}
if [[ -L "$BACKUP_ROOT" ]]; then
  echo "Backup directory must not be a symlink." >&2
  exit 1
fi
mkdir -p -- "$BACKUP_ROOT"
chmod 700 "$BACKUP_ROOT"

COMPOSE=(docker compose --env-file "$ENV_FILE" --file "$COMPOSE_FILE")
# A running autoscaler keeps running when its profile is switched off, so its
# commands name the profile explicitly.
AUTOSCALER_COMPOSE=("${COMPOSE[@]}" --profile autoscale)
"${COMPOSE[@]}" exec -T postgres pg_isready --username sixsentences --dbname sixsentences \
  >/dev/null

LOCK_DIR="$BACKUP_ROOT/.sixsentences-state-operation.lock"
if ! mkdir -m 700 "$LOCK_DIR" 2>/dev/null; then
  echo "Another backup or restore owns $LOCK_DIR; refusing to overlap state operations." >&2
  exit 1
fi

# A scaled service has one container per replica; it runs while any of them does.
was_running() {
  local service="$1"
  local container_id
  while IFS= read -r container_id || [[ -n "$container_id" ]]; do
    [[ -n "$container_id" ]] || continue
    if [[ "$(docker inspect --format '{{.State.Running}}' "$container_id")" == "true" ]]; then
      return 0
    fi
  done < <("${COMPOSE[@]}" ps --quiet "$service")
  return 1
}

# The application services of the active profile: one API process or one per
# deployable, and the workers that serve their lanes.
profile_services() {
  "${COMPOSE[@]}" config --services | grep -E "$1" || true
}

RUNNING_API=()
RUNNING_WORKERS=()
TEMP_DIR=""
while IFS= read -r service; do
  [[ -n "$service" ]] && was_running "$service" && RUNNING_API+=("$service")
done < <(profile_services '^(api|identity|library|research|writing|datahub|studies|platform)$')
while IFS= read -r service; do
  [[ -n "$service" ]] && was_running "$service" && RUNNING_WORKERS+=("$service")
done < <(profile_services '^worker(-[a-z]+)?$')
AUTOSCALER_RUNNING=false

image_identity() {
  local service="$1"
  local container_id
  if ! container_id="$("${COMPOSE[@]}" ps --all --quiet "$service")" \
    || [[ -z "$container_id" ]]; then
    printf 'unavailable'
    return
  fi
  docker inspect --format '{{.Config.Image}}|{{.Image}}' "$container_id" 2>/dev/null \
    || printf 'unavailable'
}

# Every Python service runs the image migrate was created from.
API_IMAGE_IDENTITY="$(image_identity migrate)"
WORKER_IMAGE_IDENTITY="$API_IMAGE_IDENTITY"
WEB_IMAGE_IDENTITY="$(image_identity web)"
POSTGRES_IMAGE_IDENTITY="$(image_identity postgres)"
PROXY_IMAGE_IDENTITY="$(image_identity proxy)"

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FINAL_DIR="$BACKUP_ROOT/$TIMESTAMP"
[[ ! -e "$FINAL_DIR" && ! -L "$FINAL_DIR" ]] || {
  echo "Backup target already exists: $FINAL_DIR" >&2
  exit 1
}
TEMP_DIR="$(mktemp -d "$BACKUP_ROOT/.pending-$TIMESTAMP.XXXXXX")"

start_previously_running_services() {
  local services=()
  services+=(${RUNNING_API[@]+"${RUNNING_API[@]}"})
  services+=(${RUNNING_WORKERS[@]+"${RUNNING_WORKERS[@]}"})
  # API readiness requires a live worker. Start both together, without pulling
  # in any service that was stopped before this backup began.
  if [[ ${#services[@]} -gt 0 ]]; then
    "${COMPOSE[@]}" up --no-deps --detach --wait --wait-timeout 180 "${services[@]}" >/dev/null
  fi
}

resume_autoscaler() {
  if [[ "${AUTOSCALER_RUNNING:-false}" == true ]]; then
    "${AUTOSCALER_COMPOSE[@]}" up --no-deps --detach --wait --wait-timeout 180 autoscaler >/dev/null
  fi
}

resume_services() {
  local status=$?
  trap - EXIT HUP INT TERM
  start_previously_running_services || true
  resume_autoscaler || true
  if [[ $status -ne 0 ]]; then
    if [[ -n "$TEMP_DIR" ]]; then
      rm -rf -- "$TEMP_DIR"
    fi
    echo "Backup failed; services that were running were restarted." >&2
  fi
  rmdir -- "$LOCK_DIR" 2>/dev/null || true
  exit "$status"
}
trap resume_services EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# The autoscaler would add replicas to the services this backup stops, so it
# pauses while they are stopped.
AUTOSCALER_IDS="$("${AUTOSCALER_COMPOSE[@]}" ps --quiet autoscaler)"
if [[ -n "$AUTOSCALER_IDS" ]]; then
  AUTOSCALER_RUNNING=true
  "${AUTOSCALER_COMPOSE[@]}" stop --timeout 40 autoscaler >/dev/null
fi
if [[ ${#RUNNING_WORKERS[@]} -gt 0 ]]; then
  "${COMPOSE[@]}" stop --timeout 310 "${RUNNING_WORKERS[@]}" >/dev/null
fi
if [[ ${#RUNNING_API[@]} -gt 0 ]]; then
  "${COMPOSE[@]}" stop --timeout 30 "${RUNNING_API[@]}" >/dev/null
fi

"${COMPOSE[@]}" exec -T postgres sh -eu -c \
  'exec pg_dump --format=custom --no-owner --no-privileges --username "$POSTGRES_USER" --dbname "$POSTGRES_DB"' \
  >"$TEMP_DIR/database.dump"

"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh ops -eu -c '
  if find /data ! -type f ! -type d -print -quit | grep -q .; then
    echo "Refusing to archive a data volume containing a special file or link." >&2
    exit 1
  fi
  exec tar --hard-dereference -czf - -C /data .
' >"$TEMP_DIR/app-data.tar.gz"

"${COMPOSE[@]}" run --rm --no-deps -T --entrypoint sh ops -eu -c '
  if find /privacy ! -type f ! -type d -print -quit | grep -q .; then
    echo "Refusing to archive a privacy volume containing a special file or link." >&2
    exit 1
  fi
  if find /privacy -mindepth 1 ! -path /privacy/erasure-ledger.jsonl -print -quit \
    | grep -q .; then
    echo "Refusing to archive an unexpected privacy-volume entry." >&2
    exit 1
  fi
  exec tar --hard-dereference -czf - -C /privacy .
' >"$TEMP_DIR/privacy-data.tar.gz"

tar -tzf "$TEMP_DIR/app-data.tar.gz" >/dev/null
tar -tzf "$TEMP_DIR/privacy-data.tar.gz" >/dev/null

{
  printf 'format=1\n'
  printf 'created_utc=%s\n' "$TIMESTAMP"
  printf 'database=postgresql\n'
  printf 'database_name=sixsentences\n'
  printf 'includes=database,app-data,privacy-data\n'
  printf 'api_image=%s\n' "$API_IMAGE_IDENTITY"
  printf 'worker_image=%s\n' "$WORKER_IMAGE_IDENTITY"
  printf 'web_image=%s\n' "$WEB_IMAGE_IDENTITY"
  printf 'postgres_image=%s\n' "$POSTGRES_IMAGE_IDENTITY"
  printf 'proxy_image=%s\n' "$PROXY_IMAGE_IDENTITY"
  if command -v git >/dev/null 2>&1; then
    printf 'source_revision=%s\n' "$(git -C "$REPOSITORY_ROOT" rev-parse --verify HEAD 2>/dev/null || printf unknown)"
  else
    printf 'source_revision=unknown\n'
  fi
} >"$TEMP_DIR/METADATA"

if command -v sha256sum >/dev/null 2>&1; then
  (
    cd -P -- "$TEMP_DIR"
    sha256sum database.dump app-data.tar.gz privacy-data.tar.gz METADATA >SHA256SUMS
  )
else
  (
    cd -P -- "$TEMP_DIR"
    shasum -a 256 database.dump app-data.tar.gz privacy-data.tar.gz METADATA >SHA256SUMS
  )
fi
chmod -R go-rwx "$TEMP_DIR"
mv -- "$TEMP_DIR" "$FINAL_DIR"

start_previously_running_services
resume_autoscaler \
  || echo "The autoscaler did not start again; start it with: docker compose up --detach autoscaler" >&2
rmdir -- "$LOCK_DIR"
trap - EXIT HUP INT TERM

echo "Backup completed: $FINAL_DIR"
echo "Keep a separately encrypted copy and test restore with deploy/community/restore.sh."
