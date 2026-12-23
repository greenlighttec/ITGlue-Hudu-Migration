#!/bin/sh
# Starts a fresh local Supabase with our schema for the tests (15 seconds), or removes it:  supabase/test.sh up|down
set -eu
cd "$(dirname "$0")/.."
dc() { docker compose --env-file /dev/null -f compose.supabase.yaml -f compose.test.yaml "$@"; }
[ -f supabase/local/publishable.env ] || uv run --project backend python supabase/keys.py supabase/local
dc down -v --remove-orphans
[ "${1:-up}" = down ] && exit
dc up -d --wait
SECRETS_DIR=supabase/local/secrets DB_HOST=127.0.0.1 DB_PORT=55432 DB_SSLMODE=disable uv run --project backend hudutools migrate --folder db
