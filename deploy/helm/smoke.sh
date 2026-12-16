#!/usr/bin/env bash
# A smoke test of the Helm chart on a throwaway kind cluster (ADR-033, point 11).
#
#   deploy/helm/smoke.sh            # up, install, wait, helm test, down
#   deploy/helm/smoke.sh --keep     # leave the cluster and the registry for a look
#   deploy/helm/smoke.sh --down     # only throw them away
#
# What it does: builds the login service and the bridge (the console is off in the chart by default) from this checkout,
# pushes them into a local registry the cluster pulls from (so the chart's digest form,
# name@sha256:..., works), makes the keys and a self-signed certificate, installs the chart
# with the bundled NATS, stands in for Keycloak and Mattermost with a static web server (the
# services only need their addresses to start), waits for readiness and runs `helm test` when
# the chart has tests. A development check, not a deployment: nothing here is a secret.
#
# Needs: docker, kind, kubectl, helm, openssl, curl, and Go (for `nk`, built once into the work dir).
# It touches only the cluster and the registry container named below and its work dir (SMOKE_DIR,
# else a temporary one; it holds the generated keys and is removed unless --keep).
set -euo pipefail

CLUSTER=${SMOKE_CLUSTER:-choirbus-smoke}
REGISTRY=${SMOKE_REGISTRY:-choirbus-smoke-registry}
REG_PORT=${SMOKE_REG_PORT:-5001}
NS=${SMOKE_NAMESPACE:-choirbus}
REL=${SMOKE_RELEASE:-cb}
NK_VERSION=v0.4.17
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
WORK=${SMOKE_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/choirbus-smoke.XXXXXX")}
# Helper images the chart takes by digest. Tags only name what is pulled; the digest is read
# after the push to the local registry.
INIT_IMAGE=${SMOKE_INIT_IMAGE:-busybox:1.37}
RELOADER_IMAGE=${SMOKE_RELOADER_IMAGE:-natsio/nats-server-config-reloader:0.18.2}
TESTS_IMAGE=${SMOKE_TESTS_IMAGE:-natsio/nats-box:0.18.0}

say() { printf '%s\n' "$*" >&2; }
keep=0 down=0
for a in "$@"; do
    case $a in
        --keep) keep=1 ;;
        --down) down=1 ;;
        *) say "usage: smoke.sh [--keep|--down]"; exit 2 ;;
    esac
done

teardown() {
    kind delete cluster --name "$CLUSTER" >/dev/null 2>&1 || true
    docker rm -f "$REGISTRY" >/dev/null 2>&1 || true
}
if [ $down = 1 ]; then teardown; say "down: cluster $CLUSTER and registry $REGISTRY removed"; exit 0; fi
for t in docker kind kubectl helm openssl go curl; do
    command -v "$t" >/dev/null || { say "needs $t on PATH"; exit 1; }
done
if kind get clusters 2>/dev/null | grep -qx "$CLUSTER"; then
    say "cluster $CLUSTER exists: run --down first"; exit 1
fi
finish() {
    local rc=$?
    if [ $keep = 1 ]; then
        [ $rc = 0 ] || say "FAILED (exit $rc); kept: kubectl --context kind-$CLUSTER, or --down"
    else
        [ $rc = 0 ] || say "FAILED (exit $rc); the cluster is thrown away"
        teardown
        rm -rf "$WORK"
    fi
    exit $rc
}
trap finish EXIT

umask 077
mkdir -p "$WORK/bin"

# --- a registry the cluster pulls from -------------------------------------
say "== registry and cluster"
docker rm -f "$REGISTRY" >/dev/null 2>&1 || true
docker run -d --name "$REGISTRY" --restart=no -p "127.0.0.1:$REG_PORT:5000" registry:2 >/dev/null
cat > "$WORK/kind.yaml" <<EOF
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
containerdConfigPatches:
  - |-
    [plugins."io.containerd.grpc.v1.cri".registry]
      config_path = "/etc/containerd/certs.d"
EOF
kind create cluster --name "$CLUSTER" --config "$WORK/kind.yaml" --wait 120s >/dev/null
docker network connect kind "$REGISTRY" 2>/dev/null || true
for node in $(kind get nodes --name "$CLUSTER"); do
    docker exec "$node" mkdir -p "/etc/containerd/certs.d/localhost:$REG_PORT"
    printf '[host."http://%s:5000"]\n' "$REGISTRY" |
        docker exec -i "$node" tee "/etc/containerd/certs.d/localhost:$REG_PORT/hosts.toml" >/dev/null
done
kubectl create namespace "$NS" >/dev/null

# push <local image> <name>: pushes into the registry, prints name@sha256:... as the cluster sees it.
push() {
    local src=$1 name=$2 dst="localhost:$REG_PORT/$2" digest
    docker tag "$src" "$dst:smoke"
    docker push "$dst:smoke" >/dev/null
    # The registry's own answer: the digest the local engine reports can differ (an image store
    # that keeps an index), and the cluster pulls by what the registry holds.
    digest=$(curl -sfI -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json' \
        "http://127.0.0.1:$REG_PORT/v2/$name/manifests/smoke" | tr -d '\r' | sed -n 's/^[Dd]ocker-[Cc]ontent-[Dd]igest: //p')
    [ -n "$digest" ] || { say "no digest for $name from the registry"; return 1; }
    printf '%s %s\n' "localhost:$REG_PORT/$name" "$digest"
}

say "== images from this checkout"
docker build -q -t choirbus-smoke/auth "$ROOT/services/auth" >/dev/null
docker build -q -t choirbus-smoke/bridge "$ROOT/services/bridge" >/dev/null
read -r auth_repo auth_digest < <(push choirbus-smoke/auth choirbus-auth)
read -r bridge_repo bridge_digest < <(push choirbus-smoke/bridge choirbus-bridge)
for img in "$INIT_IMAGE" "$RELOADER_IMAGE" "$TESTS_IMAGE"; do docker pull -q "$img" >/dev/null; done
read -r INIT_REPO INIT_DIGEST < <(push "$INIT_IMAGE" smoke-init)
read -r RELOADER_REPO RELOADER_DIGEST < <(push "$RELOADER_IMAGE" smoke-reloader)
read -r TESTS_REPO TESTS_DIGEST < <(push "$TESTS_IMAGE" smoke-tests)

# --- keys, certificate, Secrets ---------------------------------------------
say "== keys and certificate"
GOBIN="$WORK/bin" go install "github.com/nats-io/nkeys/nk@$NK_VERSION"
nk() { "$WORK/bin/nk" "$@"; }
key() { nk -gen "$1" > "$WORK/$2.seed"; nk -inkey "$WORK/$2.seed" -pubout; }
SERVICE_USER=$(key user callout)
ISSUER=$(key account issuer)
XKEY=$(key curve xkey)
JS_USER=$(key user js)
bridge_user=$(key user bridge)
openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=choirbus-smoke CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" -keyout "$WORK/ca-key.pem" -out "$WORK/ca.pem" 2>/dev/null
SAN="DNS:$REL-nats,DNS:$REL-nats.$NS,DNS:$REL-nats.$NS.svc,DNS:localhost"
openssl req -newkey rsa:2048 -nodes -subj "/CN=$REL-nats" -keyout "$WORK/server-key.pem" \
    -out "$WORK/server.csr" 2>/dev/null
printf 'subjectAltName=%s\nauthorityKeyIdentifier=keyid\nbasicConstraints=CA:FALSE\n' "$SAN" > "$WORK/server.ext"
openssl x509 -req -in "$WORK/server.csr" -CA "$WORK/ca.pem" -CAkey "$WORK/ca-key.pem" -CAcreateserial \
    -days 2 -extfile "$WORK/server.ext" -out "$WORK/server.pem" 2>/dev/null

# The stand-ins' certificate, from the same CA: the login service and the bridge refuse plain http
# to a host that is not loopback, and trust the CA through SSL_CERT_FILE (extraEnv below).
openssl req -newkey rsa:2048 -nodes -subj "/CN=stub" -keyout "$WORK/stub-key.pem" -out "$WORK/stub.csr" 2>/dev/null
printf 'subjectAltName=DNS:stub,DNS:stub.%s,DNS:stub.%s.svc\nauthorityKeyIdentifier=keyid\nbasicConstraints=CA:FALSE\n' "$NS" "$NS" > "$WORK/stub.ext"
openssl x509 -req -in "$WORK/stub.csr" -CA "$WORK/ca.pem" -CAkey "$WORK/ca-key.pem" -CAcreateserial \
    -days 2 -extfile "$WORK/stub.ext" -out "$WORK/stub.pem" 2>/dev/null
kubectl -n "$NS" create secret tls stub-tls --cert="$WORK/stub.pem" --key="$WORK/stub-key.pem" >/dev/null
kubectl -n "$NS" create secret tls nats-tls --cert="$WORK/server.pem" --key="$WORK/server-key.pem" >/dev/null
kubectl -n "$NS" create secret generic nats-ca --from-file=ca.pem="$WORK/ca.pem" >/dev/null
kubectl -n "$NS" create secret generic auth-keys \
    --from-file=nats.seed="$WORK/callout.seed" --from-file=issuer.seed="$WORK/issuer.seed" \
    --from-file=xkey.seed="$WORK/xkey.seed" --from-file=js.seed="$WORK/js.seed" >/dev/null
kubectl -n "$NS" create secret generic bridge-keys \
    --from-file=nats.seed="$WORK/bridge.seed" --from-literal=mm.token=smoke-not-a-token >/dev/null

# --- stand-ins for Keycloak and Mattermost -------------------------------------
# The services need their addresses to start; a static server answers the JWKS document
# (no keys: no login works) and the bridge's bot lookup; Mattermost's WebSocket stays unanswered (the bridge retries and stays ready).
# It listens on 443 itself: the chart's network policies let the pods reach Keycloak and Mattermost
# only on 443 (networkPolicy.egress), and a policy matches the pod's port, not the Service's (#1158).
# The pod's safe sysctl lets the unprivileged nginx bind it.
say "== stand-ins for Keycloak and Mattermost"
kubectl -n "$NS" apply -f - >/dev/null <<EOF
apiVersion: v1
kind: ConfigMap
metadata: {name: stub}
data:
  default.conf: |
    server {
      listen 443 ssl;
      ssl_certificate /tls/tls.crt;
      ssl_certificate_key /tls/tls.key;
      default_type application/json;
      location = /api/v4/users/me { return 200 '{"id":"smokebotsmokebotsmokebot01","username":"smoke-bridge"}'; }
      location / { return 200 '{"keys":[]}'; }
    }
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: stub}
spec:
  replicas: 1
  selector: {matchLabels: {app: stub}}
  template:
    metadata: {labels: {app: stub}}
    spec:
      securityContext:
        sysctls: [{name: net.ipv4.ip_unprivileged_port_start, value: "0"}]
      containers:
        - name: nginx
          image: nginxinc/nginx-unprivileged:1.27-alpine
          ports: [{containerPort: 443}]
          volumeMounts: [{name: conf, mountPath: /etc/nginx/conf.d}, {name: tls, mountPath: /tls}]
      volumes: [{name: conf, configMap: {name: stub}}, {name: tls, secret: {secretName: stub-tls}}]
---
apiVersion: v1
kind: Service
metadata: {name: stub}
spec:
  selector: {app: stub}
  ports: [{port: 443, targetPort: 443}]
EOF
kubectl -n "$NS" rollout status deploy/stub --timeout=180s >/dev/null

# --- the install -----------------------------------------------------------------
say "== helm install"
NATS_URL="tls://$REL-nats.$NS.svc:4222"
cat > "$WORK/values.yaml" <<EOF
secretMounts:
  initImage: $INIT_REPO@$INIT_DIGEST
auth:
  image: {repository: $auth_repo, digest: "$auth_digest"}
  bridgeNkey: $bridge_user
  natsUrl: $NATS_URL
  natsCa: {name: nats-ca, key: ca.pem}
  keycloak:
    issuer: https://stub.$NS.svc/realms/smoke
    jwksUrl: https://stub.$NS.svc/realms/smoke/protocol/openid-connect/certs
    clientId: smoke
  memberGroup: smoke-members
  extraEnv: {SSL_CERT_FILE: /run/choirbus/nats-ca.pem}
  secrets:
    natsSeed: {name: auth-keys, key: nats.seed}
    issuerSeed: {name: auth-keys, key: issuer.seed}
    xkeySeed: {name: auth-keys, key: xkey.seed}
    jsSeed: {name: auth-keys, key: js.seed}
nats:
  keys: {serviceUser: $SERVICE_USER, jsUser: $JS_USER, issuer: $ISSUER, xkey: $XKEY}
  tls: {secretName: nats-tls}
  storage: {size: 1Gi}
  reloader: {image: $RELOADER_REPO@$RELOADER_DIGEST}
bridge:
  image: {repository: $bridge_repo, digest: "$bridge_digest"}
  natsUrl: $NATS_URL
  natsCa: {name: nats-ca, key: ca.pem}
  mattermost: {url: https://stub.$NS.svc, team: smoke}
  extraEnv: {SSL_CERT_FILE: /run/choirbus/nats-ca.pem}
  secrets:
    natsSeed: {name: bridge-keys, key: nats.seed}
    mmToken: {name: bridge-keys, key: mm.token}
    natsCa: {name: nats-ca, key: ca.pem}
EOF
# The chart's keys for the helper image of `helm test` exist only on a chart that has the tests.
if [ -f "$ROOT/deploy/helm/choirbus/templates/tests/bus.yaml" ]; then
    printf 'tests:\n  image: %s@%s\n  ca: {name: nats-ca, key: ca.pem}\n' "$TESTS_REPO" "$TESTS_DIGEST" >> "$WORK/values.yaml"
fi
helm install "$REL" "$ROOT/deploy/helm/choirbus" -n "$NS" -f "$WORK/values.yaml"

say "== readiness"
kubectl -n "$NS" rollout status "statefulset/$REL-nats" --timeout=180s
kubectl -n "$NS" rollout status "deploy/$REL-auth" --timeout=180s
# The bridge starts only when the login service has made its buckets (#957, 0.120.0): the rights
# for that are in the chart's copy of the NATS configuration from the version that has them. On a
# chart without them the bridge's crash loop is expected and is not waited for.
if grep -q 'STREAM.CREATE.KV_BUS_BRIDGE' "$ROOT/deploy/helm/choirbus/files/nats-server.example.conf"; then
    kubectl -n "$NS" rollout status "deploy/$REL-bridge" --timeout=180s
else
    say "bridge not waited for: this chart's NATS configuration lacks the rights for the login service to make the bridge's buckets (#957)"
fi
kubectl -n "$NS" get pods

if [ -f "$ROOT/deploy/helm/choirbus/templates/tests/bus.yaml" ]; then
    say "== helm test"
    helm test "$REL" -n "$NS" --logs
else
    say "== helm test skipped: this chart has no tests/ yet"
fi
say "smoke: ok"
