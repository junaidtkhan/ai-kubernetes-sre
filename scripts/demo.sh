#!/usr/bin/env bash
# Run the demo in a local kind cluster.
#
# Usage: ./scripts/demo.sh up      create the cluster and deploy everything
#        ./scripts/demo.sh ports   connect to Prometheus and Loki (keep running)
#        ./scripts/demo.sh down    delete the cluster
set -euo pipefail
cd "$(dirname "$0")/.."

cluster=ai-sre
context="kind-$cluster"

# Always name the context, so that this never touches another cluster.
kube() { kubectl --context "$context" "$@"; }

up() {
  for tool in docker kind kubectl; do
    command -v "$tool" > /dev/null || { echo "Install $tool first." >&2; exit 1; }
  done

  if ! kind get clusters 2> /dev/null | grep -qx "$cluster"; then
    kind create cluster --name "$cluster" --wait 120s
  fi

  docker build -q -t checkout-service:1.0 checkout
  kind load docker-image checkout-service:1.0 --name "$cluster"

  kube apply -f kubernetes/namespace.yaml
  # The database first, so that the healthy service does not start with a crash.
  kube apply -f kubernetes/postgres.yaml
  kube -n demo rollout status deployment/postgres --timeout=300s
  kube apply -f kubernetes/checkout.yaml -f kubernetes/monitoring.yaml \
    -f kubernetes/logging.yaml

  for workload in demo/deployment/checkout-service \
    demo/deployment/checkout-traffic monitoring/deployment/kube-state-metrics \
    monitoring/deployment/prometheus logging/deployment/loki \
    logging/daemonset/fluent-bit; do
    kube -n "${workload%%/*}" rollout status "${workload#*/}" --timeout=300s
  done

  ./scripts/agent-access.sh demo "$context"
  echo "The demo is ready. Next, run: ./scripts/demo.sh ports"
}

ports() {
  trap 'kill $(jobs -p) 2> /dev/null' EXIT
  kube -n monitoring port-forward svc/prometheus 9090:9090 &
  kube -n logging port-forward svc/loki 3100:3100 &
  wait
}

case "${1:-}" in
  up) up ;;
  ports) ports ;;
  down) kind delete cluster --name "$cluster" ;;
  *) sed -n '4,6s/^# *//p' "$0"; exit 1 ;;
esac
