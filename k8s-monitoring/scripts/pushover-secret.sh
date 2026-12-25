#!/usr/bin/env bash
# Asks for the Pushover keys and saves them as a Secret. They never appear in the shell history or in `ps`.
# Usage: pushover-secret.sh KUBE_CONTEXT
set -euo pipefail
context=$1
echo "User key: https://pushover.net   App token: https://pushover.net/apps/clone/prometheus"
read -rsp "Pushover user key: " user_key; echo
read -rsp "Pushover app token: " token; echo
[[ -n $user_key && -n $token ]] || { echo "Both are required" >&2; exit 1; }

kubectl --context "$context" -n monitoring-personal create secret generic pushover --dry-run=client -o yaml \
  --from-file=user-key=<(printf %s "$user_key") --from-file=token=<(printf %s "$token") |
  kubectl --context "$context" apply --server-side --force-conflicts --field-manager=k8s-monitoring -f -
