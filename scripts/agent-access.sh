#!/usr/bin/env bash
# Give the agent read-only access to one namespace. Run it again to renew the
# token, which lasts 24 hours.
#
# Usage: ./scripts/agent-access.sh [namespace] [context]
# Default: the demo namespace of your current context.
set -euo pipefail
cd "$(dirname "$0")/.."

namespace="${1:-demo}"
context="${2:-$(kubectl config current-context)}"
output="${AGENT_KUBECONFIG:-$HOME/.kube/ai-sre-agent-config}"

if [[ ! "$namespace" =~ ^[a-z0-9]([-a-z0-9]*[a-z0-9])?$ ]]; then
  echo "Invalid namespace: $namespace" >&2
  exit 1
fi

admin() { kubectl --context "$context" "$@"; }

echo "Granting read-only access to namespace $namespace in context $context"
sed "s/namespace: demo/namespace: $namespace/" kubernetes/rbac.yaml | admin apply -f -

token="$(admin -n "$namespace" create token sre-agent --duration=24h)"
# JSON is valid YAML, so the cluster settings can be copied as they are.
cluster="$(admin config view --minify --flatten -o jsonpath='{.clusters[0].cluster}')"
cluster_name="$(admin config view --minify -o jsonpath='{.clusters[0].name}')"

mkdir -p "$(dirname "$output")"
(
  umask 077
  cat > "$output" <<CONFIG
apiVersion: v1
kind: Config
current-context: sre-agent
clusters:
  - name: "$cluster_name"
    cluster: $cluster
users:
  - name: sre-agent
    user:
      token: $token
contexts:
  - name: sre-agent
    context:
      cluster: "$cluster_name"
      user: sre-agent
      namespace: $namespace
CONFIG
)
chmod 600 "$output"

# Check the result instead of trusting it. "can-i" exits with 1 for "no".
can() { kubectl --kubeconfig "$output" -n "$namespace" auth can-i "$@" 2>/dev/null || true; }

if [[ "$(can list pods)" != yes ]]; then
  echo "The agent cannot read pods. Check your cluster's access rules." >&2
  exit 1
fi
for action in "delete pods" "patch deployments" "get secrets"; do
  if [[ "$(can $action)" != no ]]; then
    echo "Stopping: the agent must not be able to $action." >&2
    rm -f "$output"
    exit 1
  fi
done

if [[ ! -f .env ]]; then
  sed "s|^KUBECONFIG=.*|KUBECONFIG=$output|" .env.example > .env
  echo "Created .env"
fi

echo "Agent kubeconfig: $output (read-only, valid for 24 hours)"
