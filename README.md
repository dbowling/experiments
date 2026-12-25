# experiments

Small, self-contained experiments. Each lives in its own folder.

| Folder | What it shows |
| --- | --- |
| [`dagger-ci`](dagger-ci/) | Build a slim multi-arch container with Dagger in GitHub Actions, bundle it for Kustomize and Helm, scan it with Trivy, and publish to ttl.sh. |
| [`gha-ci`](gha-ci/) | A container pipeline in plain GitHub Actions that other repositories adopt by ref: multi-arch build, Trivy, Helm, Kustomize and Kyverno checks, then publish to ttl.sh with cosign signatures and SBOM attestations. |
| [`k8s-monitoring`](k8s-monitoring/) | A Prometheus stack for a local OrbStack cluster: silences and dashboards as custom resources, a personal Alertmanager beside the official one, and ntfy and Pushover notifications. Installs with Helm, ArgoCD or Terraform. |
