#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEV_DIR="$ROOT/docker/dev"
PROD_DIR="$ROOT/docker/prod"
VERSION_FILE="$ROOT/VERSION"

usage() {
  cat <<USAGE
EGM Digitizer CLI

Usage: ./cli.sh <env> <command> [args]
       ./cli.sh ver <patch|minor|major>

Dev commands (source is mounted; both servers reload on change):
  up              Build and start the stack
  down            Stop the stack
  restart [svc]   Restart all or one service
  logs [svc]      Tail logs
  status          Show containers
  shell be|fe     Shell into the backend or frontend
  test [args]     Backend pytest (needs the stack up)
  lint            ruff (backend) and tsc (frontend)

Prod commands:
  build | up | down | restart [svc] | logs [svc] | status
  smoke           Digitize the PNG example through the running stack

Settings live in docker/<env>/.env, created from .env.example on first use.
USAGE
}

die() { echo "ERROR: $*" >&2; exit 1; }

env_value() { grep -E "^$2=" "$1" 2>/dev/null | tail -n1 | cut -d= -f2- || true; }

ensure_env() { # ensure_env <dir>
  if [[ ! -f "$1/.env" ]]; then
    cp "$1/.env.example" "$1/.env"
    echo "Created ${1#"$ROOT"/}/.env from .env.example"
  fi
}

dc_dev() {
  ensure_env "$DEV_DIR"
  HOST_UID="$(id -u)" HOST_GID="$(id -g)" docker compose --project-directory "$DEV_DIR" \
    -f "$DEV_DIR/docker-compose.yml" "$@"
}

dc_prod() {
  ensure_env "$PROD_DIR"
  local files=(-f "$PROD_DIR/docker-compose.yml")
  [[ -z "$(env_value "$PROD_DIR/.env" SITE_HOST)" ]] || files+=(-f "$PROD_DIR/docker-compose.proxy.yml")
  APP_VERSION="$(head -n 1 "$VERSION_FILE")" docker compose --project-directory "$PROD_DIR" "${files[@]}" "$@"
}

run_dev() {
  local cmd="${1:-}"; shift || true
  case "$cmd" in
    up)
      # Create the mount point as the current user; Docker would create it owned by root.
      mkdir -p "$ROOT/frontend/node_modules"
      dc_dev up -d --build -V --wait "$@"
      local port; port="$(env_value "$DEV_DIR/.env" FRONTEND_PORT)"
      echo "EGM Digitizer (dev): http://localhost:${port:-5473}"
      ;;
    down) dc_dev down "$@" ;;
    restart) dc_dev restart "$@" ;;
    logs) dc_dev logs -f --tail=200 "$@" ;;
    status) dc_dev ps "$@" ;;
    shell)
      case "${1:-}" in
        be) dc_dev exec backend bash ;;
        fe) dc_dev exec frontend bash ;;
        *) die "usage: ./cli.sh dev shell be|fe" ;;
      esac ;;
    test) dc_dev exec -T backend pytest "$@" ;;
    lint)
      dc_dev exec -T backend ruff check .
      dc_dev exec -T frontend npm run typecheck
      ;;
    *) usage; exit 1 ;;
  esac
}

# Submit the PNG example through nginx and wait for a calibrated result.
smoke() {
  local host port base session="cli-smoke-test" job status
  host="$(env_value "$PROD_DIR/.env" SITE_HOST)"
  port="$(env_value "$PROD_DIR/.env" APP_PORT)"
  if [[ -n "$host" ]]; then base="https://$host"; else base="http://127.0.0.1:${port:-8473}"; fi
  curl -fsS "$base/" >/dev/null || die "the web app does not answer at $base"
  job="$(curl -fsS -H "X-Session-ID: $session" \
    -F "recordings=@$ROOT/examples/egm.png" -F "references=@$ROOT/examples/egm_reference.png" \
    "$base/api/v1/jobs" | grep -oE '"id":"[0-9a-f]+"' | cut -d'"' -f4)"
  for _ in $(seq 120); do
    status="$(curl -fsS -H "X-Session-ID: $session" "$base/api/v1/jobs/$job")"
    grep -qE '"status":"(queued|processing)"' <<<"$status" || break
    sleep 1
  done
  curl -fsS -X DELETE -H "X-Session-ID: $session" "$base/api/v1/jobs/$job" || true
  grep -q '"status":"completed"' <<<"$status" && grep -q '"amplitude_unit":"mV"' <<<"$status" \
    || die "smoke test failed: $status"
  echo "Smoke test passed: $base"
}

run_prod() {
  local cmd="${1:-}"; shift || true
  case "$cmd" in
    build) dc_prod build "$@" ;;
    up)
      dc_prod up -d --build --wait "$@"
      local host port
      host="$(env_value "$PROD_DIR/.env" SITE_HOST)"
      port="$(env_value "$PROD_DIR/.env" APP_PORT)"
      if [[ -n "$host" ]]; then echo "EGM Digitizer: https://$host"; else echo "EGM Digitizer: http://localhost:${port:-8473}"; fi
      ;;
    down) dc_prod down "$@" ;;
    restart) dc_prod restart "$@" ;;
    logs) dc_prod logs -f --tail=200 "$@" ;;
    status) dc_prod ps "$@" ;;
    smoke) smoke ;;
    *) usage; exit 1 ;;
  esac
}

bump_version() {
  local major minor patch new
  IFS=. read -r major minor patch < "$VERSION_FILE"
  case "${1:-}" in
    patch) patch=$((patch + 1)) ;;
    minor) minor=$((minor + 1)); patch=0 ;;
    major) major=$((major + 1)); minor=0; patch=0 ;;
    *) die "usage: ./cli.sh ver patch|minor|major" ;;
  esac
  new="$major.$minor.$patch"
  echo "$new" > "$VERSION_FILE"
  git -C "$ROOT" commit -m "chore: bump version to $new" -- VERSION
  git -C "$ROOT" tag "v$new"
  echo "Version $new (tag v$new)"
}

case "${1:-help}" in
  dev) shift; run_dev "$@" ;;
  prod) shift; run_prod "$@" ;;
  ver) shift; bump_version "$@" ;;
  help | -h | --help) usage ;;
  *) usage; exit 1 ;;
esac
