# Installs the same charts, with the same values and versions, as the Taskfile.
# Use one or the other in a cluster, not both.

provider "kubernetes" {
  config_path    = var.kubeconfig
  config_context = var.kube_context
}

provider "helm" {
  kubernetes = {
    config_path    = var.kubeconfig
    config_context = var.kube_context
  }
}

locals {
  # { KPS_CHART_VERSION = "1.2.3", ... }
  versions = {
    for pair in regexall("(?m)^([A-Z_]+)=(\\S+)$", file("${path.module}/../versions.env")) : pair[0] => pair[1]
  }

  # Everything after kube-prometheus-stack, which has to be first because it brings the CRDs
  charts = {
    blackbox-exporter = {
      name       = "blackbox-exporter"
      namespace  = "monitoring"
      repository = "oci://ghcr.io/prometheus-community/charts"
      chart      = "prometheus-blackbox-exporter"
      version    = local.versions.BLACKBOX_CHART_VERSION
    }
    grafana-operator = {
      name       = "grafana-operator"
      namespace  = "monitoring"
      repository = "oci://ghcr.io/grafana/helm-charts"
      chart      = "grafana-operator"
      version    = local.versions.GRAFANA_OPERATOR_CHART_VERSION
    }
    silence-operator-official = {
      name       = "silence-operator"
      namespace  = "monitoring"
      repository = "oci://gsoci.azurecr.io/charts/giantswarm"
      chart      = "silence-operator"
      version    = local.versions.SILENCE_OPERATOR_CHART_VERSION
    }
    silence-operator-personal = {
      name       = "silence-operator"
      namespace  = "monitoring-personal"
      repository = "oci://gsoci.azurecr.io/charts/giantswarm"
      chart      = "silence-operator"
      version    = local.versions.SILENCE_OPERATOR_CHART_VERSION
    }
    thanos = {
      name       = "thanos"
      namespace  = "monitoring"
      repository = "https://charts.bitnami.com/bitnami"
      chart      = "thanos"
      version    = local.versions.THANOS_CHART_VERSION
    }
  }
}

resource "kubernetes_namespace_v1" "this" {
  for_each = toset(["monitoring", "monitoring-personal"])

  metadata {
    name = each.key
  }
}

resource "random_password" "grafana" {
  length  = 32
  special = false
}

resource "kubernetes_secret_v1" "grafana_admin" {
  metadata {
    name      = "grafana-admin"
    namespace = kubernetes_namespace_v1.this["monitoring"].metadata[0].name
  }
  data = {
    admin-user     = "admin"
    admin-password = random_password.grafana.result
  }
}

resource "helm_release" "kps" {
  name        = "kps"
  namespace   = kubernetes_secret_v1.grafana_admin.metadata[0].namespace
  repository  = "https://prometheus-community.github.io/helm-charts"
  chart       = "kube-prometheus-stack"
  version     = local.versions.KPS_CHART_VERSION
  values      = [file("${path.module}/../values/kps.yaml")]
  max_history = 5
  timeout     = 600
}

resource "helm_release" "this" {
  for_each   = local.charts
  depends_on = [helm_release.kps, kubernetes_namespace_v1.this]

  name        = each.value.name
  namespace   = each.value.namespace
  repository  = each.value.repository
  chart       = each.value.chart
  version     = each.value.version
  values      = [file("${path.module}/../values/${each.key}.yaml")]
  max_history = 5
  # The personal silence-operator isn't ready until manifests/ adds its ClusterRoleBinding
  wait = false
}

# Terraform owns the platform, ArgoCD owns what changes often: dashboards, silences, routes.
# This is one custom resource whose CRD is already there, so Terraform can plan it. The many
# resources inside manifests/ would be a poor fit: their CRDs come from the charts above.
resource "kubernetes_manifest" "argocd_manifests" {
  count      = var.argocd_manifests ? 1 : 0
  depends_on = [helm_release.this]

  manifest = {
    apiVersion = "argoproj.io/v1alpha1"
    kind       = "Application"
    metadata = {
      name      = "lab-manifests"
      namespace = "argocd"
      labels    = { lab = "k8s-monitoring" }
      # `terraform destroy` then waits for ArgoCD to remove the resources while the operators still
      # run. Otherwise their finalizers would block the deletion of the namespaces.
      finalizers = ["resources-finalizer.argocd.argoproj.io"]
    }
    spec = {
      project = var.argocd_project
      destination = {
        server    = "https://kubernetes.default.svc"
        namespace = "monitoring"
      }
      source = {
        repoURL        = "https://github.com/dbowling/experiments.git"
        targetRevision = var.git_revision
        path           = "k8s-monitoring/manifests"
      }
      syncPolicy = {
        automated = {
          prune    = true
          selfHeal = true
        }
        syncOptions = ["ServerSideApply=true"]
      }
    }
  }
}
