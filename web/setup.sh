#!/bin/sh
# Creates the secrets and .env once. Existing files are kept. Three secrets come from your Supabase project; their files start empty.
set -eu
cd "$(dirname "$0")"
umask 077
dir=${SECRETS:-secrets}
mkdir -p "$dir"
new() { file=$1; shift; [ -s "$dir/$file" ] || { "$@" > "$dir/$file"; echo "created $dir/$file"; }; }
for name in db_api_password db_launcher_password; do new "$name" openssl rand -hex 24; done
new data_key openssl rand -base64 32
new jwt_private.pem openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256
new jwt_public.pem openssl pkey -in "$dir/jwt_private.pem" -pubout
for name in supabase_secret_key db_owner_password db_ca.crt turnstile_secret; do [ -f "$dir/$name" ] || : > "$dir/$name"; done
# Compose mounts these files as they are; the containers run as user 10001, not as you. The folder itself stays private.
chmod 700 "$dir"
chmod 644 "$dir"/*
[ -n "${SECRETS:-}" ] && exit
[ -f .env ] || { cp .env.example .env; echo "created .env"; }
for name in supabase_secret_key db_owner_password db_ca.crt turnstile_secret; do [ -s "$dir/$name" ] || echo "still empty: $dir/$name (see docs/guide.md, Install)"; done
