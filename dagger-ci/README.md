# dagger-ci

A proof of concept showing that a [Dagger](https://dagger.io) pipeline, run from GitHub Actions, can:

- build a **slim multi-arch container** (`linux/amd64` and `linux/arm64`) on a security-focused base image
- **bundle** Kustomize and Helm deployments for it
- run a basic **security and best-practices scan** that can fail the build
- **publish** the image and chart (here, to the throwaway registry [ttl.sh](https://ttl.sh))

The app itself doesn't matter. It's an ~80-line Go HTTP server that returns its version and architecture.

## Choices

| Concern | Choice | Why |
| --- | --- | --- |
| Pipeline | Dagger module, **Python SDK** (`ci/`) | The pipeline is ordinary code that runs the same on a laptop and in CI. |
| Base image | **`cgr.dev/chainguard/static`**, pinned by digest | Wolfi-based, a ~115 KB layer, non-root (`65532`), usually zero CVEs, and signed by Chainguard. The whole image is under 3 MB compressed. |
| Multi-arch | Go cross-compilation, with no QEMU | The runtime image only copies in a binary, so nothing has to *run* on arm64 during the build. |
| Scanner | **Trivy** 0.77.0, pinned by digest | One tool covers image CVEs, secrets, and Kubernetes misconfigurations in the rendered Kustomize and Helm output. It also produces the SBOMs. |
| Publish | **ttl.sh** | Anonymous and needs no secrets. Images expire after 24h, which suits a demo. |

Every tool image in `ci/src/dagger_ci/main.py` is pinned by digest. Trivy 0.69.4 through 0.69.6 were [compromised in March 2026](https://github.com/aquasecurity/trivy/security/advisories/GHSA-69fq-xp46-6x23). That's a reminder not to trust floating tags for security tooling.

## Layout

```
dagger-ci/
├── dagger.json                 # Dagger module (source in ci/)
├── ci/src/dagger_ci/main.py    # the pipeline
├── app/                        # the Go service and its tests
└── deploy/
    ├── kustomize/
    │   ├── base/               # Namespace (restricted PSA), SA, Deployment, Service, NetworkPolicy
    │   └── overlays/{dev,prod} # prod: 3 replicas, PDB, topology spread, more resources
    └── helm/dagger-ci-hello/   # the same app as a Helm chart, with values.schema.json
```

## What `ci` does

```mermaid
flowchart LR
  src[source] --> test[gofmt, go vet, go test]
  src --> lint[helm lint --strict]
  src --> build[cross-compile amd64 + arm64]
  build --> img[Chainguard static image per platform]
  img --> smoke[smoke test: run as a service, curl it]
  img --> scanimg[trivy image: CVEs, secrets, SBOM]
  src --> render[kustomize build dev/prod, helm template]
  render --> scancfg[trivy config: misconfigurations]
  src --> scanfs[trivy fs: deps, secrets]
  scanimg & scancfg & scanfs --> gate{"gate: HIGH/CRITICAL"}
  test & lint & smoke --> gate
  gate -->|"publish=true"| pub[push multi-arch image + chart, re-render with digest]
  gate --> dist[dist/]
  pub --> dist
```

`dagger call ci export --path dist` produces:

```
dist/
├── image/dagger-ci-hello-<version>.oci.tar   # multi-arch OCI tarball
├── helm/dagger-ci-hello-<version>.tgz        # packaged chart, defaulting to this image
├── manifests/                                # rendered helm.yaml, kustomize-dev.yaml, kustomize-prod.yaml
├── sbom/dagger-ci-hello-{amd64,arm64}.cdx.json
├── reports/                                  # Trivy JSON and table for each scan
└── summary.md                                # also written to the GitHub job summary
```

### The security gate

The gate **fails** the run when there's a fixable vulnerability, a secret, or a failed misconfiguration check at a severity listed in `--fail-on` (default `HIGH,CRITICAL`). Findings below that are still counted in `summary.md` and saved in `reports/`.

Right now it reports exactly one finding, a MEDIUM, **KSV-0125: "image from an untrusted registry"**. That's accurate: ttl.sh is an anonymous public registry. It's left visible on purpose. To see the gate fail on it, run `dagger call --fail-on MEDIUM,HIGH,CRITICAL scan`.

## GitHub Actions

[`.github/workflows/dagger-ci.yml`](../.github/workflows/dagger-ci.yml) runs the Dagger CLI through `dagger/dagger-for-github` and calls the module's `ci` function:

| Trigger | Publishes? |
| --- | --- |
| Pull request touching `dagger-ci/**` | No: build, bundle, scan only |
| Push to `main` | Yes, to `ttl.sh/dagger-ci-hello-5c0f9e7a` |
| Manual run (`workflow_dispatch`) | Only if the `publish` input is ticked |

The version is `0.1.0-g<short sha>`. That string is the image tag, the chart version, and the chart's `appVersion`. After a publish, the bundled manifests and the packaged chart reference the image **by digest**, not by tag. The `dist/` directory is uploaded as a workflow artifact either way.

## Running it locally

You need Docker (or another container runtime) and the [Dagger CLI](https://docs.dagger.io/install) v0.21.12.

```sh
cd dagger-ci
dagger functions                                  # list every step
dagger call test                                  # gofmt, vet, unit tests
dagger call smoke-test                            # run the image and curl it
dagger call container --platform linux/arm64      # inspect one platform's image
dagger call manifests export --path /tmp/out      # rendered Kustomize and Helm YAML
dagger call scan                                  # every Trivy scan, gated
dagger call ci export --path dist                 # the whole pipeline, like CI
dagger call --image-repo ttl.sh/my-name-$RANDOM ci --publish   # publish somewhere else
```

Try the result:

```sh
docker run --rm -p 8080:8080 ttl.sh/dagger-ci-hello-5c0f9e7a:<version>   # within 24h of a main build
curl localhost:8080/
helm install hello oci://ttl.sh/dagger-ci-hello-5c0f9e7a/charts/dagger-ci-hello --version <version> -n dagger-ci-hello --create-namespace
kubectl apply -f dist/manifests/kustomize-prod.yaml
```

## Maintenance

- **Bump a pinned image:** `docker buildx imagetools inspect <image>:<tag>`, then paste the index digest into the constants at the top of `ci/src/dagger_ci/main.py`. Chainguard's free tier only publishes `latest`, so those images are pinned by digest alone.
- The Trivy vulnerability database refreshes at least once a day, even when Dagger's cache is warm.

## Next steps (not done here)

- Sign the image and attach the SBOM as an attestation with cosign keyless signing (GitHub OIDC). ttl.sh images expire too fast for that to be worth it.
- Publish to GHCR instead of ttl.sh. Add `with_registry_auth` and give the workflow `packages: write`.
- Pin the workflow's actions to commit SHAs, and let Dependabot or Renovate bump them.
- Upload Trivy's SARIF output to GitHub code scanning.
