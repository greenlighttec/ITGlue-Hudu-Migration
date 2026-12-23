#!/bin/sh
# Fails on known vulnerabilities of Medium or higher that .trivyignore.yaml does not accept.  ./scan.sh packages|images
set -eu
cd "$(dirname "$0")"
if [ "$1" = packages ]; then
  today=$(date +%F)
  ignore=$(awk -v today="$today" '/- id:/ {id=$3} /expired_at:/ {if ($2 > today) print "--ignore-vuln", id}' .trivyignore.yaml)
  cd backend
  list=$(mktemp)
  uv export -q --frozen --no-emit-project > "$list"
  # shellcheck disable=SC2086
  uv run pip-audit -r "$list" --disable-pip $ignore
  cd ../frontend
  npm audit --package-lock-only --audit-level=moderate
else
  proxy=$(sed -n 's/.*image: \(tecnativa.*\)/\1/p' compose.yaml)
  for image in hudutools-backend hudutools-web hudutools-db "$proxy"; do
    docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -v "$PWD/.trivyignore.yaml:/ignore.yaml:ro" -v hudutools-trivy:/root/.cache ${TRIVY_DOCKER_ARGS:-} \
      aquasec/trivy:0.77.0 image -q ${TRIVY_ARGS:-} --scanners vuln --severity MEDIUM,HIGH,CRITICAL --ignorefile /ignore.yaml --exit-code 1 "$image"
  done
fi
