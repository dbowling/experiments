"""Build, bundle and scan a slim multi-arch container with Dagger.

A proof of concept: cross-compile a tiny Go service, package it on a
Chainguard static base for linux/amd64 and linux/arm64, render Kustomize and
Helm deployments, scan everything with Trivy, then optionally publish the image
and chart to ttl.sh and sign both with cosign, attaching each platform's SBOM
as a signed attestation.
"""

from .main import DaggerCi as DaggerCi
