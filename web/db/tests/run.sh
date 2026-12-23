#!/bin/sh
# Runs the pgTAP tests in the local Supabase that supabase/test.sh started. They leave nothing behind.
set -eu
cd "$(dirname "$0")/../.."
out=$(docker compose --env-file /dev/null -f compose.supabase.yaml -f compose.test.yaml exec -T supabase-db psql -qXAt -v ON_ERROR_STOP=1 -h 127.0.0.1 -U postgres < db/tests/rls.sql)
echo "$out" | grep -Ev '^$'
if echo "$out" | grep -q '^not ok' || ! echo "$out" | grep -Eq '^1\.\.[1-9]'; then echo "FAILED"; exit 1; fi
