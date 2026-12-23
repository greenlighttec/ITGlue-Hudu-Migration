#!/bin/sh
# Starts the demo from scratch with an owner to sign in as. It never touches a real installation: other project name, other database.
#   ./demo.sh          then open http://127.0.0.1:8090
#   ./demo.sh down     removes it again
set -eu
cd "$(dirname "$0")"
dc() { docker compose -f compose.yaml -f compose.demo.yaml "$@"; }
[ -f .env ] || ./setup.sh
dc down -v --remove-orphans
[ "${1:-}" = down ] && exit
dc up -d "${@:---build}"
export OWNER_PASSWORD=example-demo-password
dc run --rm --no-deps -T -e OWNER_PASSWORD migrate hudutools create-owner --tenant "Example MSP" --email owner@example.com
dc run --rm --no-deps -T migrate hudutools set-tenant --tenant "Example MSP" --rate 1.20
echo "http://127.0.0.1:8090  owner@example.com / $OWNER_PASSWORD"
