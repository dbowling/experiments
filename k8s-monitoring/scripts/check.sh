#!/usr/bin/env bash
# Offline checks: the ArgoCD copies match, and Kustomize can render everything. No cluster needed.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=versions.env
source versions.env
status=0
fail() { echo "check: $*" >&2; status=1; }

pinned() { # FILE VERSION
  grep -qE "^ +targetRevision: $2\$" "argocd/apps/$1.yaml" ||
    fail "argocd/apps/$1.yaml doesn't have version $2 from versions.env"
}
pinned kps "$KPS_CHART_VERSION"
pinned blackbox-exporter "$BLACKBOX_CHART_VERSION"
pinned grafana-operator "$GRAFANA_OPERATOR_CHART_VERSION"
pinned silence-operator-official "$SILENCE_OPERATOR_CHART_VERSION"
pinned silence-operator-personal "$SILENCE_OPERATOR_CHART_VERSION"
pinned thanos "$THANOS_CHART_VERSION"

for dir in manifests manifests-pushover argocd/apps; do
  kubectl kustomize "$dir" >/dev/null || fail "$dir doesn't render"
done

[[ $status -eq 0 ]] && echo "check: ok"
exit "$status"
