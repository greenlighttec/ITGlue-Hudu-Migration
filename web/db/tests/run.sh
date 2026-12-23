#!/bin/sh
# Applies the schema to a throwaway database and runs the pgTAP tests. Usage: db/tests/run.sh [image]
set -eu
cd "$(dirname "$0")/.."
image=${1:-hudutools-pgtap}
name=hudutools-pgtap-$$
docker run -d --rm --name "$name" -e POSTGRES_PASSWORD=test -v "$PWD:/db:ro" "$image" >/dev/null
trap 'docker rm -f "$name" >/dev/null' EXIT
until docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres; do sleep 0.3; done
docker exec "$name" sh -c 'for f in /db/*.sql; do psql -qX -v ON_ERROR_STOP=1 -1 -U postgres -f "$f"; done'
out=$(docker exec "$name" psql -qXAt -v ON_ERROR_STOP=1 -U postgres -f /db/tests/rls.sql)
echo "$out" | grep -Ev '^$'
if echo "$out" | grep -q '^not ok' || ! echo "$out" | grep -Eq '^1\.\.[1-9]'; then echo "FAILED"; exit 1; fi
