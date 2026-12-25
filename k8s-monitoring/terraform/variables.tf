variable "kubeconfig" {
  description = "Path of the kubeconfig file."
  type        = string
  default     = "~/.kube/config"
}

variable "kube_context" {
  description = "The kubeconfig context to install into. Named explicitly so the current context doesn't matter."
  type        = string
  default     = "orbstack"
}

variable "argocd_manifests" {
  description = <<-EOT
    Hybrid mode: also create an ArgoCD Application that keeps ../manifests in sync from Git.
    Needs ArgoCD in the cluster. When false, apply them with `task manifests`.
  EOT
  type        = bool
  default     = false
}

variable "git_revision" {
  description = "The branch, tag or commit ArgoCD follows in hybrid mode."
  type        = string
  default     = "main"
}

variable "argocd_project" {
  description = "The ArgoCD project for the hybrid-mode Application. It must exist and allow this repository."
  type        = string
  default     = "default"
}
