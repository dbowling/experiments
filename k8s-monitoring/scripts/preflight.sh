#!/usr/bin/env bash
# Read-only checks before an install. Usage: preflight.sh KUBE_CONTEXT
set -euo pipefail
context=$1
fail() { echo "preflight: $*" >&2; exit 1; }

for tool in kubectl helm openssl; do
  command -v "$tool" >/dev/null || fail "$tool is not installed"
done
grep -qxF -- "$context" <<<"$(kubectl config get-contexts -o name)" ||
  fail "no kube context named '$context'. Is Kubernetes on in OrbStack? (orb start k8s)"
kubectl --context "$context" get --raw /readyz --request-timeout 10s >/dev/null ||
  fail "the '$context' cluster doesn't answer"

# Two Prometheus Operators fight over the same resources, and Helm refuses CRDs it doesn't own
others=$(kubectl --context "$context" get deploy -A \
  -o jsonpath='{range .items[*]}{.metadata.namespace}/{.metadata.name}{" "}{.spec.template.spec.containers[*].image}{"\n"}{end}' |
  grep -E '/(prometheus-operator|grafana-operator|silence-operator):' |
  grep -vE '^(monitoring/(kps-kube-prometheus-stack-operator|grafana-operator|silence-operator)|monitoring-personal/silence-operator) ' || true)
[[ -z $others ]] || fail "these operators are already installed and would clash:"$'\n'"$others"

# ArgoCD would undo Helm's changes, and the other way round
if kubectl --context "$context" get crd applications.argoproj.io >/dev/null 2>&1; then
  apps=$(kubectl --context "$context" get applications.argoproj.io -A -l lab=k8s-monitoring -o name)
  [[ -z $apps ]] || fail "ArgoCD manages this lab here. Change it through Git, or see 'Moving into ArgoCD' in README.md"
fi
echo "preflight: ok ($context)"
