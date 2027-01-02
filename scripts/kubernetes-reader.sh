#!/usr/bin/env bash
# Lets D-aquila look at a Kubernetes cluster, and prints the connection code for its settings.
#
#   bash kubernetes-reader.sh                                       makes the account, or repairs it, and prints the code
#   bash kubernetes-reader.sh --address https://192.0.2.10:6443     when D-aquila reaches the cluster at another address than this server
#   bash kubernetes-reader.sh --name "Lab"                          what D-aquila calls this cluster
#   bash kubernetes-reader.sh --remove                              takes the account out again. The code is worth nothing then.
#
# Run it where kubectl works with the rights of an administrator. It makes a namespace, an account that may list nodes and pods and
# nothing else, and a key for it. It changes nothing else in the cluster, and nothing on the servers.

set -euo pipefail

SPACE=d-aquila ACCOUNT=d-aquila-reader ADDRESS="" NAME="" REMOVE=false

die() { echo "ERROR: $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --address) ADDRESS="${2:-}"; [ -n "$ADDRESS" ] || die "--address needs an address such as https://192.0.2.10:6443"; shift 2 ;;
    --name) NAME="${2:-}"; [ -n "$NAME" ] || die "--name needs a name"; shift 2 ;;
    --remove) REMOVE=true; shift ;;
    -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "Unknown option: $1" ;;
  esac
done

command -v kubectl >/dev/null 2>&1 || die "kubectl is not here. Run this on a server where kubectl works."
kubectl version >/dev/null 2>&1 || die "kubectl does not reach the cluster. Try 'kubectl get nodes' first."

if [ "$REMOVE" = true ]; then
  kubectl delete clusterrolebinding "$ACCOUNT" --ignore-not-found
  kubectl delete clusterrole "$ACCOUNT" --ignore-not-found
  kubectl -n "$SPACE" delete secret "$ACCOUNT" --ignore-not-found
  kubectl -n "$SPACE" delete serviceaccount "$ACCOUNT" --ignore-not-found
  echo "The account is gone. The namespace $SPACE stays, as something else may be in it."
  exit 0
fi

kubectl get namespace "$SPACE" >/dev/null 2>&1 || kubectl create namespace "$SPACE" >/dev/null
kubectl apply -f - >/dev/null <<YAML
apiVersion: v1
kind: ServiceAccount
metadata: {name: $ACCOUNT, namespace: $SPACE}
automountServiceAccountToken: false
---
apiVersion: v1
kind: Secret
type: kubernetes.io/service-account-token
metadata:
  name: $ACCOUNT
  namespace: $SPACE
  annotations: {kubernetes.io/service-account.name: $ACCOUNT}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata: {name: $ACCOUNT}
rules:
- apiGroups: [""]
  resources: [nodes, pods]
  verbs: [get, list]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata: {name: $ACCOUNT}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: $ACCOUNT}
subjects:
- {kind: ServiceAccount, name: $ACCOUNT, namespace: $SPACE}
YAML

# The cluster writes the key into the secret a moment later.
token="" ca=""
for _ in $(seq 30); do
  token="$(kubectl -n "$SPACE" get secret "$ACCOUNT" -o 'jsonpath={.data.token}')"
  ca="$(kubectl -n "$SPACE" get secret "$ACCOUNT" -o 'jsonpath={.data.ca\.crt}')"
  [ -z "$token" ] || [ -z "$ca" ] || break
  sleep 1
done
[ -n "$token" ] && [ -n "$ca" ] || die "The cluster made no key for the account. Look at: kubectl -n $SPACE describe secret $ACCOUNT"
token="$(printf '%s' "$token" | base64 -d)"

if [ -z "$ADDRESS" ]; then
  ADDRESS="$(kubectl config view --minify -o 'jsonpath={.clusters[0].cluster.server}')"
  case "$ADDRESS" in
    https://127.*|https://localhost*|https://\[::1\]*)
      # Small clusters name themselves so. From another server that leads nowhere.
      own="$(hostname -I 2>/dev/null | cut -d' ' -f1)"
      [ -n "$own" ] || die "The cluster calls itself $ADDRESS. Add --address with an address that D-aquila can reach."
      case "$own" in *:*) own="[$own]" ;; esac
      port="${ADDRESS#https://}"; port="${port##*:}"; port="${port%%/*}"
      case "$port" in ''|*[!0-9]*) port=443 ;; esac
      ADDRESS="https://$own:$port" ;;
  esac
fi
case "$ADDRESS" in https://?*) ;; *) die "The address has to begin with https:// ($ADDRESS)" ;; esac
[ -n "$NAME" ] || NAME="$(kubectl config view --minify -o 'jsonpath={.clusters[0].name}')"
# What would break the code is left out.
NAME="$(printf '%s' "${NAME:-kubernetes}" | tr -d '"\\' | tr -d '[:cntrl:]')"
ADDRESS="$(printf '%s' "$ADDRESS" | tr -d '"\\[:cntrl:]')"

code="$(printf '{"name":"%s","address":"%s","ca":"%s","token":"%s"}' "$NAME" "$ADDRESS" "$ca" "$token" | base64 | tr -d '\n')"
cat <<TEXT

D-aquila can look at this cluster now: $NAME ($ADDRESS)
Copy this code into D-aquila, Settings, Connections, Kubernetes. Whoever has it can read the lists of nodes and pods, so keep it to yourself.
D-aquila의 관리/설정, 연결, 쿠버네티스에 이 코드를 붙여 넣으세요. 이 코드로 노드와 파드의 목록을 읽을 수 있으니 다른 사람에게 보이지 마세요.

KUBE1.$code

TEXT
