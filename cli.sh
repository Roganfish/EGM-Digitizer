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
  user add <name> Create or reset a password (empty input generates one)
  user remove <name> | user list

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

AUTH_FILE="$PROD_DIR/auth/htpasswd"

# Password protection is on for a public host, or when AUTH_REALM asks for it.
auth_required() {
  local realm
  realm="$(env_value "$PROD_DIR/.env" AUTH_REALM)"
  [[ -n "$(env_value "$PROD_DIR/.env" SITE_HOST)" || (-n "$realm" && "$realm" != "off") ]]
}

valid_user() { [[ "$1" =~ ^[A-Za-z0-9._-]+$ ]] || die "user names may use letters, digits, . _ -"; }

# set_password <name> <password>: add or replace one entry of the password file.
set_password() {
  local hash tmp
  hash="$(printf '%s' "$2" | openssl passwd -6 -stdin)"
  mkdir -p "$(dirname "$AUTH_FILE")"
  tmp="$(mktemp "$AUTH_FILE.XXXXXX")"
  { grep -v "^$1:" "$AUTH_FILE" 2>/dev/null || true; printf '%s:%s\n' "$1" "$hash"; } >"$tmp"
  chmod 644 "$tmp" # nginx runs as another user; the file holds only salted hashes
  mv "$tmp" "$AUTH_FILE"
}

remove_user() {
  local tmp
  grep -q "^$1:" "$AUTH_FILE" 2>/dev/null || die "no such user: $1"
  tmp="$(mktemp "$AUTH_FILE.XXXXXX")"
  grep -v "^$1:" "$AUTH_FILE" >"$tmp" || true
  chmod 644 "$tmp"
  mv "$tmp" "$AUTH_FILE"
}

random_password() {
  local chars
  chars="$(head -c 1024 /dev/urandom | LC_ALL=C tr -dc 'A-HJ-NP-Za-km-z2-9')"
  printf '%s' "${chars:0:20}"
}

manage_users() {
  local action="${1:-}" name="${2:-}" password=""
  case "$action" in
    add)
      valid_user "$name"
      if [[ -t 0 ]]; then
        read -r -s -p "Password for $name (empty to generate): " password; echo
      else
        read -r password || true
      fi
      if [[ -z "$password" ]]; then
        password="$(random_password)"
        echo "Password for $name (shown only now): $password"
      fi
      [[ ${#password} -ge 12 ]] || die "use at least 12 characters"
      set_password "$name" "$password"
      echo "Saved $name."
      ;;
    remove) valid_user "$name"; remove_user "$name"; echo "Removed $name." ;;
    list) [[ ! -f "$AUTH_FILE" ]] || cut -d: -f1 "$AUTH_FILE" ;;
    *) die "usage: ./cli.sh prod user add <name> | remove <name> | list" ;;
  esac
}

# Submit the PNG example through nginx and wait for a calibrated result.
smoke() {
  local host port base session="cli-smoke-test" job status
  host="$(env_value "$PROD_DIR/.env" SITE_HOST)"
  port="$(env_value "$PROD_DIR/.env" APP_PORT)"
  if [[ -n "$host" ]]; then base="https://$host"; else base="http://127.0.0.1:${port:-8473}"; fi

  local curl=(curl -fsS)
  if auth_required; then
    [[ "$(curl -s -o /dev/null -w '%{http_code}' "$base/")" == 401 ]] || die "$base answers without a password"
    # A throwaway account, removed when the script exits. -K keeps its password out of the process list.
    local password
    password="$(random_password)"
    SMOKE_USER="smoke-$$"
    SMOKE_CONFIG="$(mktemp)"
    set_password "$SMOKE_USER" "$password"
    trap 'remove_user "$SMOKE_USER"; rm -f "$SMOKE_CONFIG"' EXIT
    printf 'user = "%s:%s"\n' "$SMOKE_USER" "$password" >"$SMOKE_CONFIG"
    curl+=(-K "$SMOKE_CONFIG")
  fi
  "${curl[@]}" "$base/" >/dev/null || die "the web app does not answer at $base"
  job="$("${curl[@]}" -H "X-Session-ID: $session" \
    -F "recordings=@$ROOT/examples/egm.png" -F "references=@$ROOT/examples/egm_reference.png" \
    "$base/api/v1/jobs" | grep -oE '"id":"[0-9a-f]+"' | cut -d'"' -f4)"
  for _ in $(seq 120); do
    status="$("${curl[@]}" -H "X-Session-ID: $session" "$base/api/v1/jobs/$job")"
    grep -qE '"status":"(queued|processing)"' <<<"$status" || break
    sleep 1
  done
  "${curl[@]}" -X DELETE -H "X-Session-ID: $session" "$base/api/v1/jobs/$job" || true
  grep -q '"status":"completed"' <<<"$status" && grep -q '"amplitude_unit":"mV"' <<<"$status" \
    || die "smoke test failed: $status"
  echo "Smoke test passed: $base"
}

run_prod() {
  local cmd="${1:-}"; shift || true
  case "$cmd" in
    build) dc_prod build "$@" ;;
    up)
      ensure_env "$PROD_DIR"
      if auth_required && [[ ! -s "$AUTH_FILE" ]]; then
        die "this stack requires a password: run ./cli.sh prod user add <name> first"
      fi
      mkdir -p "$PROD_DIR/auth"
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
    user) ensure_env "$PROD_DIR"; manage_users "$@" ;;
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
