# dagger-ci

A proof of concept showing that a [Dagger](https://dagger.io) pipeline, run from GitHub Actions, can:

- build a **slim multi-arch container** (`linux/amd64` and `linux/arm64`) on a security-focused base image
- **bundle** Kustomize and Helm deployments for it
- run a basic **security and best-practices scan** that can fail the build
- **publish** the image and chart, and **sign** both with cosign, attaching each platform's SBOM as a signed attestation

The app itself doesn't matter. It's an ~80-line Go HTTP server that returns its version and architecture.

> **About ttl.sh.** Everything is published to [ttl.sh](https://ttl.sh), a free, anonymous and ephemeral OCI registry run by [Replicated](https://github.com/replicatedhq/ttl.sh). You can push without an account, and the tag sets how long an image lives: `:1h`, `:12h` and so on, up to `:24h`. A tag that isn't a duration, like the version tags used here, expires after **1 hour**. cosign attaches signatures and attestations to the image as untagged OCI referrers, and ttl.sh doesn't say how long it keeps those. Once the image is gone they have nothing to verify anyway. There are no accounts, so anyone who knows a repository name can pull from it or push over it. That's why the repository name ends in a random suffix, why the bundles reference the image by digest, and why everything is signed. Don't use ttl.sh for anything you need to keep.

## Choices

| Concern | Choice | Why |
| --- | --- | --- |
| Pipeline | Dagger module, **Python SDK** (`ci/`) | The pipeline is ordinary code that runs the same on a laptop and in CI. |
| Base image | **`cgr.dev/chainguard/static`**, pinned by digest | Wolfi-based, a ~115 KB layer, non-root (`65532`), usually zero CVEs, and signed by Chainguard. The whole image is under 3 MB compressed. |
| Multi-arch | Go cross-compilation, with no QEMU | The runtime image only copies in a binary, so nothing has to *run* on arm64 during the build. |
| Scanner | **Trivy** 0.77.0, pinned by digest | One tool covers image CVEs, secrets, and Kubernetes misconfigurations in the rendered Kustomize and Helm output. It also produces the SBOMs. |
| Publish | **ttl.sh** (see above) | Anonymous and needs no secrets. Tags expire after an hour, which suits a demo. |
| Signing | **cosign** v3: keyless in CI, a key pair elsewhere | In CI, GitHub's OIDC token ties every signature to this repository's workflow, so there's no key to store or rotate. The same code signs with a key pair on a laptop. |
| Updates | **Renovate** ([`renovate.json`](../renovate.json) at the repo root) | Keeps the digest-pinned images, the SHA-pinned actions and the Dagger version current. |

Pinning is standard practice here. Every image in `ci/src/dagger_ci/main.py` is pinned by digest, and every action in the workflow by commit SHA. Builds are reproducible, and a tag moved upstream can't change what runs. Renovate proposes the updates.

## Layout

```
renovate.json                   # at the repo root: update rules for the pins below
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

`dagger.json` has to be strict JSON: Dagger rejects comments in it, and doesn't read a `dagger.json5`. The module is documented in its Python docstrings instead, which `dagger functions` and `dagger call --help` print.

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
  pub --> sign[cosign: sign image + chart, attest SBOMs, verify]
  gate --> dist[dist/]
  sign --> dist
```

`dagger call ci export --path dist` produces:

```
dist/
├── image/dagger-ci-hello-<version>.oci.tar   # multi-arch OCI tarball
├── helm/dagger-ci-hello-<version>.tgz        # packaged chart, defaulting to this image
├── manifests/                                # rendered helm.yaml, kustomize-dev.yaml, kustomize-prod.yaml
├── sbom/dagger-ci-hello-{amd64,arm64}.cdx.json
├── reports/                                  # Trivy JSON and table for each scan
├── signing/cosign.pub                        # only when signing with a key pair
└── summary.md                                # also written to the GitHub job summary
```

### The security gate

The gate **fails** the run when there's a fixable vulnerability, a secret, or a failed misconfiguration check at a severity listed in `--fail-on` (default `HIGH,CRITICAL`). Findings below that are still counted in `summary.md` and saved in `reports/`.

Right now only one check fails, a MEDIUM, **KSV-0125: "image from an untrusted registry"**, once in each of the three rendered manifests. That's accurate: ttl.sh is an anonymous public registry. It's left visible on purpose. To see the gate fail on it, run `dagger call --fail-on MEDIUM,HIGH,CRITICAL scan`.

### Signing

With `--publish`, `ci` signs what it pushed with [cosign](https://docs.sigstore.dev/cosign/signing/overview/) v3. It then verifies everything with the same commands it prints for consumers, so a signature that doesn't check out fails the run.

| What | How |
| --- | --- |
| Image | `cosign sign --recursive` signs the multi-arch index and each platform's manifest. |
| SBOMs | `cosign attest --type cyclonedx` attaches each platform's SBOM (the one Trivy made from that exact image) to that platform's digest. |
| Helm chart | `cosign sign` on the chart's OCI digest. |

How it signs depends on which secrets `ci` gets:

- **Keyless, in CI.** The workflow has `id-token: write` and passes GitHub's OIDC request URL and token to `ci` as Dagger secrets. cosign trades the token for a short-lived [Fulcio](https://docs.sigstore.dev/certificate_authority/overview/) certificate that names this repository's `.github/workflows/dagger-ci.yml` and the git ref. The signature is then recorded in the public [Rekor](https://docs.sigstore.dev/logging/overview/) transparency log. There's no key to leak. Verification requires both that workflow identity and GitHub's OIDC issuer. Rekor entries are permanent and public, even after ttl.sh drops the image.
- **Key pair, anywhere.** Pass `--cosign-key` and `--cosign-password`. This mode is offline: nothing goes to Rekor, and the public key is exported to `dist/signing/cosign.pub`.

With neither, `--publish` still pushes, and `summary.md` says the result is unsigned. Pull requests never publish, so they never sign.

The job summary prints the exact verify commands, digests included. For a CI build they look like this:

```sh
cosign verify \
  --certificate-identity-regexp '^https://github\.com/dbowling/experiments/\.github/workflows/dagger\-ci\.yml@refs/' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  ttl.sh/dagger-ci-hello-5c0f9e7a@sha256:<index digest>

cosign verify-attestation --type cyclonedx <the same two flags> ttl.sh/dagger-ci-hello-5c0f9e7a@sha256:<platform digest>
cosign verify <the same two flags> ttl.sh/dagger-ci-hello-5c0f9e7a/charts/dagger-ci-hello@sha256:<chart digest>
```

The identity accepts the workflow on any branch, so a manual run on a pull request's branch can be checked too. To accept only builds of `main`, end the pattern with `@refs/heads/main$` instead.

## GitHub Actions

[`.github/workflows/dagger-ci.yml`](../.github/workflows/dagger-ci.yml) runs the Dagger CLI through `dagger/dagger-for-github` and calls the module's `ci` function:

| Trigger | Publishes and signs? |
| --- | --- |
| Pull request touching `dagger-ci/**` | No: build, bundle, scan only |
| Push to `main` | Yes, to `ttl.sh/dagger-ci-hello-5c0f9e7a` |
| Manual run (`workflow_dispatch`) | Only if the `publish` input is ticked |

The version is `0.1.0-g<short sha>`. That string is the image tag, the chart version, and the chart's `appVersion`. After a publish, the bundled manifests and the packaged chart reference the image **by digest**, not by tag. The `dist/` directory is uploaded as a workflow artifact either way.

Each push (the image, the chart, then the signatures) gives up after 10 minutes, so a registry that stalls fails the run with an error naming it, rather than hanging until the job's 30-minute timeout. A manual run can also tick `debug` for verbose Dagger logs that show where a step is stuck.

The workflow's token can only read the repository (`contents: read`). It can also request an OIDC token (`id-token: write`) for keyless signing, a permission GitHub withholds from pull requests from forks. Every action is pinned to a commit SHA, with its version in a comment for Renovate and for readers.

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
dagger call ci export --path dist                 # the whole pipeline, like a pull request run
```

To publish and sign from a laptop, use your own ttl.sh name and a cosign key pair. Keep the key outside `dagger-ci/`: Trivy's secret scan reads that directory and would fail the gate on it, which is the point.

```sh
export COSIGN_PASSWORD='pick a password'
(cd ~ && cosign generate-key-pair)                # writes ~/cosign.key and ~/cosign.pub
dagger call --image-repo ttl.sh/my-name-$RANDOM ci --publish \
  --cosign-key file://$HOME/cosign.key --cosign-password env://COSIGN_PASSWORD \
  export --path dist
cat dist/summary.md                               # what was pushed, and how to verify it
```

Try the result of a `main` build within an hour of it finishing:

```sh
docker run --rm -p 8080:8080 ttl.sh/dagger-ci-hello-5c0f9e7a:<version>
curl localhost:8080/
helm install hello oci://ttl.sh/dagger-ci-hello-5c0f9e7a/charts/dagger-ci-hello --version <version> -n dagger-ci-hello --create-namespace
kubectl apply -f dist/manifests/kustomize-prod.yaml
```

## Maintenance

- **Renovate** ([`renovate.json`](../renovate.json)) opens a pull request when:
  - a pinned image in `ci/src/dagger_ci/main.py` gets a new digest or tag
  - an action in the workflow gets a new release (Renovate updates the SHA and the version comment)
  - Dagger has a new release (Renovate bumps the CLI version in the workflow and `engineVersion` in `dagger.json` in the same pull request, because the two must match)

  It leaves the module's Python lock file alone, because Dagger generates it. It also ignores the `ttl.sh` image references, which are this pipeline's own output. The [Renovate GitHub app](https://github.com/apps/renovate) has to be installed on the repository.
- **Bump an image by hand:** `docker buildx imagetools inspect <image>:<tag>`, then paste the index digest into the constants at the top of `ci/src/dagger_ci/main.py`.
- The Trivy vulnerability database refreshes at least once a day, even when Dagger's cache is warm.

## Next steps (not done here)

- **Publish to GHCR instead of ttl.sh.** Add `with_registry_auth`, give the workflow `packages: write`, and tighten the verify identity to `refs/heads/main`.
- **Enforce signatures at deploy time.** Use the Sigstore [policy-controller](https://docs.sigstore.dev/policy-controller/overview/) or a Kyverno `verifyImages` rule, so a cluster only runs images this workflow signed.
- **Upload Trivy findings to GitHub code scanning.**
  - *How:* convert each Trivy report to SARIF (`trivy convert --format sarif`) alongside the table, and export `reports/*.sarif`. Upload each file with `github/codeql-action/upload-sarif`, giving each scan its own `category` (`trivy-image-amd64`, `trivy-manifests`, …) so GitHub tracks them separately. The job needs `security-events: write`.
  - *What it adds:* findings show up in the repository's Security tab. Alerts persist across runs and can be dismissed with a reason. New findings are annotated on the pull request's diff.
  - *Cost:* code scanning is free for public repositories. Private ones need GitHub Code Security, part of GitHub Advanced Security.
  - *Fork pull requests:* they get a read-only token, so the upload has to be skipped for them, or moved to a separate `workflow_run` workflow.
  - *Locations:* findings in the rendered manifests point at files in `dist/`, which aren't in the repository, so GitHub can't link them to source lines. Image findings have no source file at all. Scanning `deploy/helm` directly, which Trivy can render itself, would give real file paths, but then the scan wouldn't cover exactly what ships.
  - *Failing runs:* the gate currently raises before `dist/` is written, so a failing run would upload nothing, exactly when the findings matter most. The reports need exporting before the gate is enforced.
  - *Reporting vs gating:* code scanning reports findings but doesn't block merges unless branch protection requires its check. Keep the Dagger gate either way.
- **Share the generic parts.** The Trivy scan and gate, the Helm and Kustomize bundling, and the cosign signing aren't specific to this app. They could become separate Dagger modules that other repositories `dagger install` at a pinned version.
