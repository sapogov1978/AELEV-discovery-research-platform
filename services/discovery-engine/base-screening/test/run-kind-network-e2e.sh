#!/bin/sh
set -eu

SERVICE_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
KIND_BIN=${KIND_BIN:-kind}
KUBECTL_BIN=${KUBECTL_BIN:-kubectl}
CLUSTER_NAME=${AELEV_BSS_KIND_CLUSTER_NAME:-aelev-base-screening-egress-e2e}
CALICO_VERSION=${CALICO_VERSION:-v3.32.2}
CALICO_MANIFEST_SHA256=${CALICO_MANIFEST_SHA256:-a8c828a06a87c629a282ebbc424895b77f3a030251993e41ea400a743675bb02}
KEEP_CLUSTER=${AELEV_KEEP_KIND_CLUSTER:-0}
GATEWAY_IMAGE=${AELEV_EGRESS_NETWORK_E2E_IMAGE:?set the independently prepared gateway image}
CLUSTER_CREATED=0
TEMP_ROOT=$(mktemp -d)

cleanup() {
    if [ "$KEEP_CLUSTER" != "1" ] && [ "$CLUSTER_CREATED" = "1" ]; then
        "$KIND_BIN" delete cluster --name "$CLUSTER_NAME" >/dev/null 2>&1 || true
    fi
    rm -rf "$TEMP_ROOT"
}
trap cleanup EXIT INT TERM

command -v "$KIND_BIN" >/dev/null 2>&1 || { echo "kind executable not found: set KIND_BIN" >&2; exit 1; }
command -v "$KUBECTL_BIN" >/dev/null 2>&1 || { echo "kubectl executable not found: set KUBECTL_BIN" >&2; exit 1; }
command -v openssl >/dev/null 2>&1 || { echo "openssl executable not found" >&2; exit 1; }
command -v curl >/dev/null 2>&1 || { echo "curl executable not found" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 executable not found" >&2; exit 1; }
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
"$KIND_BIN" create cluster --name "$CLUSTER_NAME" --config "$SERVICE_ROOT/kubernetes/kind-config.yaml"
CLUSTER_CREATED=1

CALICO_MANIFEST="$TEMP_ROOT/calico.yaml"
curl --fail --location --silent --show-error "https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml" --output "$CALICO_MANIFEST"
printf '%s  %s\n' "$CALICO_MANIFEST_SHA256" "$CALICO_MANIFEST" | $SHA256_CHECK -c -
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" apply -f "$CALICO_MANIFEST"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace kube-system rollout status daemonset/calico-node --timeout=300s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace kube-system rollout status deployment/calico-kube-controllers --timeout=300s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace kube-system rollout status deployment/coredns --timeout=300s

docker image inspect "$GATEWAY_IMAGE" >/dev/null

python3 - "$SERVICE_ROOT/test/fixtures/egress-grant.json" "$TEMP_ROOT/grant.json" <<'PY'
import json,sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
value=json.loads(Path(sys.argv[1]).read_text())
value['identity']='spiffe://aelev.local/ns/base-screening-e2e/sa/base-screening-worker'
value['expires_at']=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()
Path(sys.argv[2]).write_text(json.dumps(value))
PY
GRANT_KEY=$(python3 -c "import hashlib; print(hashlib.sha256(b'spiffe://aelev.local/ns/base-screening-e2e/sa/base-screening-worker').hexdigest()+'.json')")
docker build --target runtime --tag aelev-base-screening:network-e2e --file "$SERVICE_ROOT/Dockerfile" "$SERVICE_ROOT"
"$KIND_BIN" load docker-image --name "$CLUSTER_NAME" "$GATEWAY_IMAGE" aelev-base-screening:network-e2e

cat >"$TEMP_ROOT/ca.cnf" <<'EOF'
[req]
distinguished_name=subject
x509_extensions=v3_ca
prompt=no
[subject]
CN=DRP Base Screening network exercise CA
[v3_ca]
basicConstraints=critical,CA:TRUE
keyUsage=critical,keyCertSign,cRLSign
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid:always,issuer
EOF
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -config "$TEMP_ROOT/ca.cnf" -keyout "$TEMP_ROOT/ca.key" -out "$TEMP_ROOT/ca.pem" >/dev/null 2>&1

cat >"$TEMP_ROOT/server.ext" <<'EOF'
subjectAltName=DNS:base-screening-egress,DNS:base-screening-egress.base-screening-e2e.svc,DNS:base-screening-egress.base-screening-e2e.svc.cluster.local
extendedKeyUsage=serverAuth
EOF
openssl req -newkey rsa:2048 -nodes -subj "/CN=base-screening-egress.base-screening-e2e.svc" -keyout "$TEMP_ROOT/server.key" -out "$TEMP_ROOT/server.csr" >/dev/null 2>&1
openssl x509 -req -days 1 -in "$TEMP_ROOT/server.csr" -CA "$TEMP_ROOT/ca.pem" -CAkey "$TEMP_ROOT/ca.key" -CAcreateserial -extfile "$TEMP_ROOT/server.ext" -out "$TEMP_ROOT/server.pem" >/dev/null 2>&1

issue_client() {
    NAME=$1
    SPIFFE_ID=$2
    printf 'subjectAltName=URI:%s\nextendedKeyUsage=clientAuth\n' "$SPIFFE_ID" >"$TEMP_ROOT/$NAME.ext"
    openssl req -newkey rsa:2048 -nodes -subj "/CN=$NAME" -keyout "$TEMP_ROOT/$NAME.key" -out "$TEMP_ROOT/$NAME.csr" >/dev/null 2>&1
    openssl x509 -req -days 1 -in "$TEMP_ROOT/$NAME.csr" -CA "$TEMP_ROOT/ca.pem" -CAkey "$TEMP_ROOT/ca.key" -CAcreateserial -extfile "$TEMP_ROOT/$NAME.ext" -out "$TEMP_ROOT/$NAME.pem" >/dev/null 2>&1
}
issue_client base-screening-worker spiffe://aelev.local/ns/base-screening-e2e/sa/base-screening-worker
issue_client rejected-worker spiffe://aelev.local/ns/base-screening-e2e/sa/revoked-worker

"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" create namespace base-screening-e2e --save-config
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e create secret generic base-screening-egress-identity --from-file=tls.crt="$TEMP_ROOT/server.pem" --from-file=tls.key="$TEMP_ROOT/server.key" --from-file=ca.pem="$TEMP_ROOT/ca.pem"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e create secret generic base-screening-worker-identity --from-file=tls.crt="$TEMP_ROOT/base-screening-worker.pem" --from-file=tls.key="$TEMP_ROOT/base-screening-worker.key" --from-file=ca.pem="$TEMP_ROOT/ca.pem"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e create secret generic rejected-base-screening-identity --from-file=tls.crt="$TEMP_ROOT/rejected-worker.pem" --from-file=tls.key="$TEMP_ROOT/rejected-worker.key" --from-file=ca.pem="$TEMP_ROOT/ca.pem"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" apply -f "$SERVICE_ROOT/kubernetes/network-e2e.yaml"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e create configmap base-screening-egress-grants --from-file="$GRANT_KEY=$TEMP_ROOT/grant.json"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e set image deployment/base-screening-egress gateway="$GATEWAY_IMAGE"
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e rollout status deployment/base-screening-egress --timeout=120s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e rollout status deployment/base-screening-network-probe --timeout=120s

DIRECT_PROBE='import socket,sys
addresses=socket.getaddrinfo("data.iana.org",443,type=socket.SOCK_STREAM)
assert addresses
try:
 socket.create_connection((addresses[0][4][0],443),timeout=3).close()
except OSError:
 print("direct-public-egress: BLOCKED")
 sys.exit(0)
raise AssertionError("direct public egress unexpectedly allowed")'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e exec deployment/base-screening-network-probe -- python -c "$DIRECT_PROBE"

GATEWAY_PROBE='import httpx,time
from base_screening.egress import GatewayConnection
from base_screening.triage import GatewayFetcher,GatewayError
connection=GatewayConnection(url="https://base-screening-egress:8080",ca_path="/identity/ca.pem",client_cert_path="/identity/tls.crt",client_key_path="/identity/tls.key",timeout_seconds=30)
fetcher=GatewayFetcher(connection,timeout_seconds=30,max_bytes=1048576,robots_max_bytes=1048576,user_agent="AELEV-Network-Exercise/1.0")
for attempt in range(20):
 try:
  snapshot=fetcher.fetch("https://data.iana.org/TLD/tlds-alpha-by-domain.txt")
  assert b"COM" in snapshot.content.splitlines()
  print("base-screening-gateway-public-egress: ALLOWED")
  break
 except (httpx.HTTPError,OSError,GatewayError):
  if attempt == 19: raise
  time.sleep(1)
client=connection.client()
document={"method":"GET","url":"https://kubernetes.default.svc","headers":{},"body":"","max_bytes":1024,"truncate":True}
response=client.post(connection.url+"/v1/fetch",json=document)
assert response.status_code == 403
assert response.headers.get("x-aelev-egress-result") != "ALLOWED"
print("gateway-cluster-destination: BLOCKED ("+response.json()["code"]+")")
document["url"]="http://169.254.169.254/latest/meta-data/"
response=client.post(connection.url+"/v1/fetch",json=document)
assert response.status_code == 403
assert response.headers.get("x-aelev-egress-result") != "ALLOWED"
print("gateway-metadata-destination: BLOCKED ("+response.json()["code"]+")")
client.close()'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e exec deployment/base-screening-network-probe -- python -c "$GATEWAY_PROBE"

IDENTITY_PROBE='import base64,httpx
document={"method":"GET","url":"https://data.iana.org/TLD/tlds-alpha-by-domain.txt","headers":{},"body":base64.b64encode(b"").decode("ascii"),"max_bytes":1024,"truncate":True}
for cert,label in [(("/rejected-identity/tls.crt","/rejected-identity/tls.key"),"revoked-workload-identity"),(None,"missing-workload-identity")]:
 with httpx.Client(verify="/identity/ca.pem",cert=cert,timeout=10) as client:
  response=client.post("https://base-screening-egress:8080/v1/fetch",json=document)
 assert response.status_code == 403, response.status_code
 assert response.json()["code"] == "EGRESS_IDENTITY_BLOCKED"
 print(label+": BLOCKED")'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e exec deployment/base-screening-network-probe -- python -c "$IDENTITY_PROBE"

REBINDING_PROBE='import socket
import gateway
config=gateway.GatewayConfig.from_env()
gateway.socket.getaddrinfo=lambda *args,**kwargs:[(socket.AF_INET,socket.SOCK_STREAM,6,"",("93.184.216.34",443)),(socket.AF_INET,socket.SOCK_STREAM,6,"",("127.0.0.1",443))]
try:
 gateway.AddressPolicy(config).resolve("rebinding.example",443)
except gateway.GatewayRejected as error:
 assert str(error) == "EGRESS_ADDRESS_NOT_GLOBAL"
 print("mixed-dns-rebinding-answer: BLOCKED")
else:
 raise AssertionError("gateway accepted a mixed public/private DNS answer")'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e exec deployment/base-screening-egress -- python -c "$REBINDING_PROBE"

"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e scale deployment/base-screening-egress --replicas=0
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e rollout status deployment/base-screening-egress --timeout=60s
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e wait --for=delete pod --selector=app=base-screening-egress --timeout=60s
GATEWAY_FAILURE_PROBE='import httpx
from base_screening.egress import GatewayConnection
connection=GatewayConnection(url="https://base-screening-egress:8080",ca_path="/identity/ca.pem",client_cert_path="/identity/tls.crt",client_key_path="/identity/tls.key",timeout_seconds=3)
try:
 with connection.client() as client:
  client.get(connection.url+"/health")
except httpx.HTTPError:
 print("gateway-outage: CLOSED")
else:
 raise AssertionError("gateway outage did not fail closed")'
"$KUBECTL_BIN" --context "kind-$CLUSTER_NAME" --namespace base-screening-e2e exec deployment/base-screening-network-probe -- python -c "$GATEWAY_FAILURE_PROBE"

echo "base-screening Kubernetes network exercise passed"
