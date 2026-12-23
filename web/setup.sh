#!/bin/sh
# Creates the secrets and .env once. Existing files are kept.
set -eu
cd "$(dirname "$0")"
umask 077
mkdir -p secrets
new() { [ -s "secrets/$1" ] || { shift_name=$1; shift; "$@" > "secrets/$shift_name"; echo "created secrets/$shift_name"; }; }
for name in db_owner_password db_api_password db_launcher_password; do new "$name" openssl rand -hex 24; done
new data_key openssl rand -base64 32
new jwt_private.pem openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256
new jwt_public.pem openssl pkey -in secrets/jwt_private.pem -pubout
[ -f secrets/turnstile_secret ] || : > secrets/turnstile_secret
# Compose mounts these files as they are; the containers run as user 10001, not as you. The folder itself stays private.
chmod 700 secrets
chmod 644 secrets/*
[ -f .env ] || { cp .env.example .env; echo "created .env: set PUBLIC_URL and the Turnstile values"; }
