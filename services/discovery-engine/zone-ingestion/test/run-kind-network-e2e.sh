#!/bin/sh
set -eu

SERVICE_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
KIND_BIN=${KIND_BIN:-kind}
KUBECTL_BIN=${KUBECTL_BIN:-kubectl}
CLUSTER_NAME=${AELEV_ZIS_KIND_CLUSTER_NAME:-aelev-zone-egress-e2e}
CALICO_VERSION=${CALICO_VERSION:-v3.32.2}
CALICO_MANIFEST_SHA256=${CALICO_MANIFEST_SHA256:-a8c828a06a87c629a282ebbc424895b77f3a030251993e41ea400a743675bb02}
KEEP_CLUSTER=${AELEV_ZIS_KEEP_KIND_CLUSTER:-0}
GATEWAY_IMAGE=${AELEV_ZIS_EGRESS_NETWORK_E2E_IMAGE:?set the independently prepared gateway image}
CLUSTER_CREATED=0
TEMP_ROOT=$(mktemp -d)

cleanup() {
    if [ "$KEEP_CLUSTER" != "1" ] && [ "$CLUSTER_CREATED" = "1" ]; then
        "$KIND_BIN" delete cluster --name "$CLUSTER_NAME" >/dev/null 2>&1 || true
    fi
    rm -rf "$TEMP_ROOT"
}
trap cleanup EXIT INT TERM

command -v "$KIND_BIN" >/dev/null 2>&1 || {
    echo "kind executable not found: set KIND_BIN" >&2
    exit 1
}
command -v "$KUBECTL_BIN" >/dev/null 2>&1 || {
    echo "kubectl executable not found: set KUBECTL_BIN" >&2
    exit 1
}
command -v openssl >/dev/null 2>&1 || {
    echo "openssl executable not found" >&2
    exit 1
}
command -v curl >/dev/null 2>&1 || {
    echo "curl executable not found" >&2
    exit 1
}
command -v python3 >/dev/null 2>&1 || {
    echo "python3 executable not found" >&2
    exit 1
}
docker image inspect "$GATEWAY_IMAGE" >/dev/null
if command -v sha256sum >/dev/null 2>&1; then
    SHA256_CHECK="sha256sum"
elif command -v shasum >/dev/null 2>&1; then
    SHA256_CHECK="shasum -a 256"
else
    echo "sha256sum or shasum executable not found" >&2
    exit 1
fi

if "$KIND_BIN" get clusters | grep -Fx -- "$CLUSTER_NAME" >/dev/null; then
    echo "refusing to replace an existing cluster" >&2
    exit 1
fi
"$KIND_BIN" create cluster \
    --name "$CLUSTER_NAME" \
    --config "$SERVICE_ROOT/kubernetes/kind-config.yaml"
CLUSTER_CREATED=1

CALICO_MANIFEST="$TEMP_ROOT/calico.yaml"
curl --fail --location --silent --show-error \
    "https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml" \
    --output "$CALICO_MANIFEST"
printf '%s  %s\n' "$CALICO_MANIFEST_SHA256" "$CALICO_MANIFEST" \
    | $SHA256_CHECK -c -
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" apply -f "$CALICO_MANIFEST"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace kube-system rollout status daemonset/calico-node \
    --timeout=300s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace kube-system rollout status deployment/calico-kube-controllers \
    --timeout=300s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace kube-system rollout status deployment/coredns \
    --timeout=300s

docker image inspect "$GATEWAY_IMAGE" >/dev/null

python3 - "$SERVICE_ROOT/config/egress-grant.json.example" "$TEMP_ROOT/grant.json" <<'PY'
import json,sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
value=json.loads(Path(sys.argv[1]).read_text())
value['identity']='spiffe://aelev.local/ns/zone-ingestion-e2e/sa/zone-worker'
value['expires_at']=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
Path(sys.argv[2]).write_text(json.dumps(value))
PY
GRANT_KEY=$(python3 -c "import hashlib; print(hashlib.sha256(b'spiffe://aelev.local/ns/zone-ingestion-e2e/sa/zone-worker').hexdigest()+'.json')")
docker build \
    --target runtime \
    --tag aelev-zone-ingestion:network-e2e \
    --file "$SERVICE_ROOT/Dockerfile" \
    "$SERVICE_ROOT"
"$KIND_BIN" load docker-image \
    --name "$CLUSTER_NAME" \
    "$GATEWAY_IMAGE" \
    aelev-zone-ingestion:network-e2e

cat >"$TEMP_ROOT/ca.cnf" <<'EOF'
[req]
distinguished_name=subject
x509_extensions=v3_ca
prompt=no
[subject]
CN=AELEV network exercise CA
[v3_ca]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always,issuer
EOF
openssl req -x509 -newkey rsa:2048 -nodes -days 1 \
    -config "$TEMP_ROOT/ca.cnf" \
    -keyout "$TEMP_ROOT/ca.key" \
    -out "$TEMP_ROOT/ca.pem" >/dev/null 2>&1

cat >"$TEMP_ROOT/server.ext" <<'EOF'
subjectAltName=DNS:zone-egress,DNS:zone-egress.zone-ingestion-e2e.svc,DNS:zone-egress.zone-ingestion-e2e.svc.cluster.local
extendedKeyUsage=serverAuth
EOF
openssl req -newkey rsa:2048 -nodes \
    -subj "/CN=zone-egress.zone-ingestion-e2e.svc" \
    -keyout "$TEMP_ROOT/server.key" \
    -out "$TEMP_ROOT/server.csr" >/dev/null 2>&1
openssl x509 -req -days 1 \
    -in "$TEMP_ROOT/server.csr" \
    -CA "$TEMP_ROOT/ca.pem" \
    -CAkey "$TEMP_ROOT/ca.key" \
    -CAcreateserial \
    -extfile "$TEMP_ROOT/server.ext" \
    -out "$TEMP_ROOT/server.pem" >/dev/null 2>&1

cat >"$TEMP_ROOT/client.ext" <<'EOF'
subjectAltName=URI:spiffe://aelev.local/ns/zone-ingestion-e2e/sa/zone-worker
extendedKeyUsage=clientAuth
EOF
openssl req -newkey rsa:2048 -nodes \
    -subj "/CN=zone-worker" \
    -keyout "$TEMP_ROOT/client.key" \
    -out "$TEMP_ROOT/client.csr" >/dev/null 2>&1
openssl x509 -req -days 1 \
    -in "$TEMP_ROOT/client.csr" \
    -CA "$TEMP_ROOT/ca.pem" \
    -CAkey "$TEMP_ROOT/ca.key" \
    -CAcreateserial \
    -extfile "$TEMP_ROOT/client.ext" \
    -out "$TEMP_ROOT/client.pem" >/dev/null 2>&1

"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" create namespace \
    zone-ingestion-e2e --save-config
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e create secret generic zone-egress-identity \
    --from-file=tls.crt="$TEMP_ROOT/server.pem" \
    --from-file=tls.key="$TEMP_ROOT/server.key" \
    --from-file=ca.pem="$TEMP_ROOT/ca.pem"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e create secret generic zone-worker-identity \
    --from-file=tls.crt="$TEMP_ROOT/client.pem" \
    --from-file=tls.key="$TEMP_ROOT/client.key" \
    --from-file=ca.pem="$TEMP_ROOT/ca.pem"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace zone-ingestion-e2e create configmap zone-egress-grants --from-file="$GRANT_KEY=$TEMP_ROOT/grant.json"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" apply \
    -f "$SERVICE_ROOT/kubernetes/network-e2e.yaml"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace zone-ingestion-e2e set image deployment/zone-egress gateway="$GATEWAY_IMAGE"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e rollout status deployment/zone-egress \
    --timeout=120s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e rollout status deployment/zone-worker-probe \
    --timeout=120s

DIRECT_PROBE='import socket,sys
addresses=socket.getaddrinfo("data.iana.org",443,type=socket.SOCK_STREAM)
assert addresses
try:
 socket.create_connection((addresses[0][4][0],443),timeout=3).close()
except OSError:
 print("direct-public-egress: BLOCKED")
 sys.exit(0)
print("direct-public-egress: UNEXPECTEDLY_ALLOWED")
sys.exit(1)'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e exec deployment/zone-worker-probe -- \
    python -c "$DIRECT_PROBE"

GATEWAY_PROBE='import httpx,time
from zone_ingestion.egress import GatewayConnection,GatewayTransport
connection=GatewayConnection(url="https://zone-egress:8080",ca_path="/identity/ca.pem",client_cert_path="/identity/tls.crt",client_key_path="/identity/tls.key",timeout_seconds=30)
client=httpx.Client(transport=GatewayTransport(connection=connection,max_response_bytes=5000000))
for attempt in range(20):
 try:
  response=client.get("https://data.iana.org/TLD/tlds-alpha-by-domain.txt")
  response.raise_for_status()
  assert b"COM" in response.content.splitlines()
  print("gateway-public-egress: ALLOWED")
  break
 except (httpx.HTTPError,OSError):
  if attempt == 19: raise
  time.sleep(1)
try:
 client.get("https://kubernetes.default.svc")
except httpx.ProxyError:
 print("gateway-private-destination: BLOCKED")
else:
 raise AssertionError("gateway allowed a cluster destination")
client.close()'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e exec deployment/zone-worker-probe -- \
    python -c "$GATEWAY_PROBE"

IDENTITY_PROBE='import base64,httpx
document={"method":"GET","url":"https://data.iana.org/TLD/tlds-alpha-by-domain.txt","headers":{},"body":base64.b64encode(b"").decode("ascii"),"max_bytes":5000000,"truncate":False}
response=httpx.post("https://zone-egress:8080/v1/fetch",json=document,verify="/identity/ca.pem",timeout=10)
assert response.status_code == 403, response.status_code
assert response.json()["code"] == "EGRESS_IDENTITY_BLOCKED"
print("missing-workload-identity: BLOCKED")'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" \
    --namespace zone-ingestion-e2e exec deployment/zone-worker-probe -- \
    python -c "$IDENTITY_PROBE"

echo "zone-ingestion Kubernetes network exercise passed"
