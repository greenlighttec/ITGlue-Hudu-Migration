#!/bin/sh
# Runs a migration, a crash and a repeat on a real Kubernetes (k3s in a container), with the Supabase and the stand-ins of the demo.
# Needs a running demo with much data:  MOCK_SCALE=50 ./demo.sh && deploy/kubernetes/test/run.sh
set -eu
cd "$(dirname "$0")/../../.."
k() { docker exec -i hudutools-k3s kubectl "$@"; }
ip() { docker inspect -f "{{(index .NetworkSettings.Networks \"$2\").IPAddress}}" "hudutools-demo-$1-1"; }
clean() {
  docker rm -fv hudutools-k3s >/dev/null 2>&1 || true
  ./demo.sh compose start launcher >/dev/null 2>&1
}
trap clean EXIT
./demo.sh compose stop launcher  # only one of the two may take the migrations
# Some machines do not let nested containers lower their OOM score; this setting of containerd is for them.
containerd=/var/lib/rancher/k3s/agent/etc/containerd
docker run -d --name hudutools-k3s --privileged --tmpfs /run --tmpfs /var/run --network hudutools-demo_out -p 127.0.0.1:8092:8092 \
  --entrypoint sh rancher/k3s:v1.34.3-k3s1 -c "mkdir -p $containerd
    printf 'version = 3\n[plugins.\"io.containerd.cri.v1.runtime\"]\n  restrict_oom_score_adj = true\n' > $containerd/nested.toml
    printf 'imports = [\"$containerd/nested.toml\"]\n{{ template \"base\" . }}\n' > $containerd/config-v3.toml.tmpl
    exec k3s server --disable traefik,metrics-server,local-storage,servicelb" >/dev/null
for image in rancher/mirrored-pause:3.6 rancher/mirrored-coredns-coredns:1.13.1; do docker image inspect "$image" >/dev/null 2>&1 || docker pull -q "$image"; done
until k get --raw /readyz >/dev/null 2>&1; do sleep 1; done
docker save rancher/mirrored-pause:3.6 rancher/mirrored-coredns-coredns:1.13.1 hudutools-backend hudutools-web | docker exec -i hudutools-k3s ctr -n k8s.io images import - >/dev/null

supabase=$(ip supabase hudutools-demo_out) database=$(ip supabase-db hudutools-demo_out) mock=$(ip mock hudutools-demo_out)
docker exec hudutools-k3s mkdir -p /apply
docker cp -q deploy/kubernetes hudutools-k3s:/apply/base
docker exec hudutools-k3s mv /apply/base/test /apply/test
cat supabase/local/publishable.env - <<END | docker exec -i hudutools-k3s sh -c 'cat > /apply/test/test.env'
SUPABASE_URL=http://$supabase:8000
SUPABASE_JWT_ISSUER=http://supabase:8000/auth/v1
DB_HOST=$database
DB_SSLMODE=disable
APP_ENV=development
ALLOW_NO_CAPTCHA=yes
PRIVATE_HUDU_HOSTS=$mock
ITGLUE_BASE_URL=http://$mock:9000/itglue
WORKER_CPUS=1
END
docker cp -q supabase/local/secrets hudutools-k3s:/secrets
k apply -f /apply/base/namespaces.yaml >/dev/null
k -n hudutools create secret generic hudutools --from-file=/secrets >/dev/null
k apply -k /apply/test >/dev/null
k -n hudutools wait --for=condition=complete job/migrate --timeout=90s
for name in api worker-api web launcher; do k -n hudutools rollout status "deploy/$name" --timeout=90s; done
docker exec -d hudutools-k3s kubectl -n hudutools port-forward --address 0.0.0.0 svc/web 8092:8080

# What a migration may reach: the worker API, not the database. This runs with the image and the rules of a migration.
# Some network plugins, k3s's among them, apply the rules a moment after a pod starts, so it asks for up to 20 seconds.
probe='import socket, sys, time
def reach(host, port):
    try: socket.create_connection((host, port), 2).close(); return True
    except OSError: return False
start = time.monotonic()
wanted = {(sys.argv[1], 5432): False, ("api.hudutools", 8000): False, ("kubernetes.default", 443): False, ("worker-api.hudutools", 8000): True}
while True:
    got = {k: reach(*k) for k in wanted}
    print(round(time.monotonic() - start, 1), "s", got, flush=True)
    if got == wanted: break
    if time.monotonic() - start > 20: sys.exit("the network rules are not enforced")
    time.sleep(0.5)'
k -n hudutools-workers create -f - >/dev/null <<END
$(python3 - "$probe" "$database" <<'PY'
import json, sys
print(json.dumps({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "probe"}, "spec": {"restartPolicy": "Never", "automountServiceAccountToken": False,
  "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
  "containers": [{"name": "probe", "image": "hudutools-backend", "imagePullPolicy": "Never", "command": ["python", "-c", sys.argv[1], sys.argv[2]],
                  "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}))
PY
)
END
k -n hudutools-workers wait --for=jsonpath='{.status.phase}'=Succeeded pod/probe --timeout=40s || { k -n hudutools-workers logs probe; exit 1; }
k -n hudutools-workers logs probe
for verb in "get secrets -n hudutools" "create pods -n hudutools" "create jobs -n hudutools" "get secrets -n hudutools-workers" "create pods -n hudutools-workers"; do
  # shellcheck disable=SC2086
  if k auth can-i $verb --as=system:serviceaccount:hudutools:launcher >/dev/null 2>&1; then echo "the launcher may $verb"; exit 1; fi
done

BASE_URL=http://127.0.0.1:8092 HUDU_URL="http://$mock:9000" KILL="docker exec hudutools-k3s kubectl -n hudutools-workers delete pod -l hudutools.run={run} --grace-period=0 --force" \
  uv run --project backend python backend/tests/e2e_resume.py || { k -n hudutools logs deploy/launcher --tail 30; k -n hudutools-workers get jobs,pods; exit 1; }
