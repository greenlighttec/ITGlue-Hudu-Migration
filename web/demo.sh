#!/bin/sh
# Starts the demo from scratch with an owner to sign in as. It never touches a real installation: own project, own Supabase, own keys.
#   ./demo.sh               builds and starts, then open http://127.0.0.1:8090
#   ./demo.sh --no-build    the same with the images that are there
#   ./demo.sh down          removes it again
#   ./demo.sh compose ...   any docker compose command for it
set -eu
cd "$(dirname "$0")"
dc() { docker compose --env-file demo.env --env-file supabase/local/publishable.env -f compose.yaml -f compose.supabase.yaml -f compose.demo.yaml "$@"; }
if [ "${1:-}" = compose ]; then shift; dc "$@"; exit; fi
if [ "${1:-}" != --no-build ] && [ "${1:-}" != down ]; then docker build -t hudutools-backend -f backend/Dockerfile .; fi
if [ ! -f supabase/local/publishable.env ]; then
  mkdir -p supabase/local
  docker run --rm --user "$(id -u):$(id -g)" -v "$PWD/supabase:/supabase" hudutools-backend python /supabase/keys.py /supabase/local
fi
SECRETS=supabase/local/secrets ./setup.sh
dc down -v --remove-orphans
[ "${1:-}" = down ] && exit
dc up -d "${@:---build}"
export OWNER_PASSWORD=example-demo-password
dc run --rm --no-deps -T -e OWNER_PASSWORD migrate hudutools create-owner --tenant "Example MSP" --email owner@example.com
dc run --rm --no-deps -T migrate hudutools set-tenant --tenant "Example MSP" --rate 1.20
echo "http://127.0.0.1:8090  owner@example.com / $OWNER_PASSWORD"
