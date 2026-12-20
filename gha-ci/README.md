# gha-ci

A container pipeline built only from GitHub Actions, meant to be adopted by
other repositories. It does what the Dagger pipeline in
[`dagger-ci/`](../dagger-ci/) does:

- tests the app;
- builds a multi-arch image (linux/amd64 and linux/arm64);
- runs Trivy on the image, the rendered Kubernetes manifests and the source;
- renders a Helm chart and Kustomize overlays, adds any plain manifests, and checks them all with Kyverno;
- once every check passes, publishes to [ttl.sh](https://ttl.sh), signs the image with cosign (keyless), attaches a CycloneDX SBOM to each platform as a signed attestation, and pushes a signed Helm chart.

A repository adopts it with one short workflow file of its own. Everything
else comes from a shared workflow called by ref, so fixes and new checks reach
every repository without a pull request in each one.

Lessons from building it, including what happens to an SBOM when an image
unpacks a JRE from a tarball, are in [LESSONS.md](LESSONS.md).

```text
 your repository (copy/paste)      shared, by ref (container-ci.yml@v1)
 ┌─────────────────────────┐       ┌──────────────────────────────────────────┐
 │ triggers, permissions   │       │ build ─▶ scan the image, per platform ─┐ │
 │ settings (YAML anchors) │ ────▶ │ render ─▶ trivy config ─▶ kyverno ─────┤ │
 │ your test job           │       │ trivy fs on the source ────────────────┤ │
 └─────────────────────────┘       │ publish: push, sign, attest, chart ◀───┘ │
                                   └──────────────────────────────────────────┘
```

A publish run, as GitHub shows it (the scan-image box holds one job per
platform):

![The job graph of a publish run: unit tests, prepare, then build, check manifests and scan source in parallel, a scan-image matrix of two jobs, then publish, sign and attest. All passed.](docs/run-graph.png)

Pull requests build and scan but never publish. Pushes to the default branch
publish. A manual run (**Actions › gha-ci › Run workflow**) publishes only when
you tick **publish**.

## Layout

| Path | What it is | How a repository gets it |
|---|---|---|
| `.github/workflows/container-ci.yml` | The shared reusable workflow: every job after your tests. | **By ref** |
| `.github/actions/trivy-scan/` | Trivy through `aquasecurity/trivy-action`. Gates on fixable findings, uploads SARIF, writes an SBOM. Has a marked spot for organization-specific steps. | **By ref** (used by the workflow) |
| `.github/actions/render-manifests/` | `helm lint`, `helm template` and `kustomize build`, by tag or by digest, plus `helm package`. | **By ref** |
| `.github/actions/policy-check/` | The Kyverno CLI with the organization's default policies. A working placeholder for your own policy tool. | **By ref** |
| `.github/actions/sign-attest/` | cosign keyless sign, CycloneDX attestations, then verification of both. | **By ref** |
| `.github/workflows/gha-ci.yml` | This repository's caller: triggers, permissions, settings and the test job. | **Copy/paste** |
| `gha-ci/workflow-templates/` | The same caller, generic, as an [organization workflow template](https://docs.github.com/en/actions/how-tos/reuse-automations/create-workflow-templates). | **Copy/paste** |
| `gha-ci/app/` | The example: a Python CLI (uv and click) that prints `hello world`, and its Dockerfile. | **Copy/paste** (as a pattern) |
| `gha-ci/deploy/helm/gha-ci-hello/` | A Helm chart for a CronJob that runs the CLI. | **Copy/paste** (follow the [values contract](#helm-values-contract)) |
| `gha-ci/deploy/kustomize/` | A Kustomize base and `dev` and `prod` overlays for the same CronJob. | **Copy/paste** (follow the [image-name contract](#kustomize-image-name-contract)) |
| `gha-ci/deploy/raw/` | Plain manifests for a `staging` environment: the same CronJob, without Helm or Kustomize. | **Copy/paste** (see [Plain manifests](#plain-manifests)) |
| `gha-ci/docs/` | Screenshots for this README. | — |
| `gha-ci/policies/` | Kyverno policies for this repository only, added to the organization defaults. | **Copy/paste** |
| `renovate.json` | [Renovate](https://docs.renovatebot.com/) updates for the SHA-pinned actions, the base images, `uv.lock` and the tool versions in the actions (see [Pinning](#pinning-v1-or-a-commit-sha)). | **Copy/paste** (the parts you need) |
| `.github/actionlint.yaml` | Silences actionlint where it hasn't caught up with new syntax (see [LESSONS.md](LESSONS.md#tooling)). | Optional |

The folder is self-contained except for `.github/`, which GitHub requires to
be at the root of the repository, and `renovate.json`, which is at the root
because Renovate reads only one config file per repository.

## Adopting it in another repository

1. **Copy the caller.** Copy
   [`gha-ci/workflow-templates/container-ci.yml`](workflow-templates/container-ci.yml)
   to `.github/workflows/container-ci.yml`. Replace `$default-branch` with your
   branch name; GitHub fills it in only when the file comes from the template
   picker. Or publish the template for the whole organization: copy both
   files in `gha-ci/workflow-templates/` to `workflow-templates/` in the
   organization's `.github` repository.
2. **Edit the settings block** at the top. Each setting is named once with an
   anchor (`&image`) and reused under `with:` (`*image`), because a reusable
   workflow's `with:` can't read `env`. Delete the settings you don't use and
   their lines under `with:`.
3. **Keep the permissions block** on the `container` job. A called workflow
   can only use what its caller grants:

   | Permission | Why |
   |---|---|
   | `contents: read` | Check out the code. |
   | `security-events: write` | Upload Trivy SARIF to code scanning. |
   | `id-token: write` | Get the OIDC token for cosign keyless signing. |
   | `packages: write` | Push to `ghcr.io`. Not needed for other registries. |

4. **Add your test job** and list it under the `container` job's `needs:`.
5. **Your Dockerfile** must build for every platform you list. With QEMU (the
   default) any Dockerfile that builds on amd64 will build for arm64, only
   slower. The smoke test runs on the runner and calls `docker run`, so the
   image itself needs no shell and can be distroless.
6. **Optional:** a Helm chart, Kustomize overlays, plain manifests and your
   own Kyverno policies, as described below.
7. **Registry.** For `ghcr.io/<owner>/<app>`, `GITHUB_TOKEN` is enough
   (the workflow logs in for you), and ttl.sh needs no login. Any other
   registry needs credentials, which the shared workflow doesn't take yet.
   `container-ci.yml` has the change written out and commented: a `secrets:`
   block under `workflow_call`, a login step in the `publish` job and a
   `helm registry login` for the chart. Its owners uncomment them and release
   a `v1.x`; you then pass the secrets from your caller with
   `secrets: inherit` or by name.
8. **Branch protection:** require the `Unit tests` and `Container / …` checks.

### Pinning: `@v1` or a commit SHA

The template calls `container-ci.yml@v1`. That's the right choice if you do
nothing else: you take every compatible change, and a breaking change would
come as `v2`.

We recommend pinning to the commit that `v1` points at and letting
[Renovate](https://docs.renovatebot.com/) move the pin. You then see each
change as a pull request, and a moved tag can't change what you run without
your review. zizmor's `unpinned-uses` audit flags the tag form for the same
reason.

```yaml
    uses: dbowling/experiments/.github/workflows/container-ci.yml@<40-char sha> # v1.2.0
```

```json5
// renovate.json5
{
  extends: ["config:recommended", "helpers:pinGitHubActionDigests"],
  packageRules: [
    {
      // Group the shared pipeline's updates into one pull request.
      matchManagers: ["github-actions"],
      matchPackageNames: ["dbowling/experiments", "dbowling/experiments/**"],
      groupName: "shared container pipeline",
    },
  ],
}
```

Renovate reads the `# v1.2.0` comment to know which release the SHA is and
proposes the next one. This repository's [`renovate.json`](../renovate.json)
does that for every action, in the workflows and in the composite actions,
and also updates the Dockerfile's base images and `uv.lock`. It waits a week
after each release before proposing it (`minimumReleaseAge`), so a broken or
compromised release has time to be pulled. Renovate needs its
[GitHub App](https://github.com/apps/renovate) installed on the repository.

The tool versions inside the composite actions (Trivy, cosign, Helm,
Kustomize, Kyverno, crane, uv) carry a `# renovate:` comment, which a regex
manager in `renovate.json` reads. Helm, Kustomize, Kyverno and crane are also
pinned by SHA-256 checksum, and Renovate can only bump the version: its pull
request, labelled `checksums`, fails until someone copies the new checksums
from the release into it. That's the shared workflow's owners' job, not each
caller's.

### Settings

These are the shared workflow's inputs. Only `image` is required.

| Input | Default | What it does |
|---|---|---|
| `image` | — | Repository to publish to, lowercase, without a tag. `ttl.sh/<name>` or `ghcr.io/<owner>/<app>`. |
| `context` | `.` | Docker build context, relative to the repository root. |
| `dockerfile` | `<context>/Dockerfile` | Path to the Dockerfile. One image per call; see [More than one image](#more-than-one-image). |
| `platforms` | `linux/amd64,linux/arm64` | Platforms to build, scan and smoke-test. QEMU is skipped when every platform is amd64 or 386. |
| `version` | see below | The image tag and chart version: `1.2.3` or `1.2.3-rc.1`, so SemVer without `+build`. A leading `v` is dropped, and CalVer such as `2026.12.1` works. Empty: `X.Y.Z` when run for a `vX.Y.Z` tag, otherwise `0.0.0-g<short sha>`. Anything else fails the run before the build. |
| `publish` | `false` | Push, sign and attest the image and chart once every check has passed. |
| `smoke-test` | — | Bash run once per platform against the built image, with `IMAGE` (a local tag) and `PLATFORM` set. Non-zero fails the build. |
| `helm-chart` | — | Chart directory. Empty skips Helm. |
| `helm-values` | — | Extra values files for lint and render, one per line. |
| `kustomize-overlays` | — | Overlay directories, one per line. Empty skips Kustomize. |
| `kustomize-image-name` | — | The placeholder image name in your overlays. |
| `manifests` | — | Plain Kubernetes YAML files or directories, one per line. Empty skips them. See [Plain manifests](#plain-manifests). |
| `manifests-image-name` | — | The placeholder image name in those manifests. Empty checks them as written. |
| `source-dir` | `.` | Directory for the source scan (dependencies and secrets), relative to the repository root. Empty or `.` scans the whole repository; the scan can't be turned off. |
| `fail-on` | `HIGH,CRITICAL` | Severities that fail any Trivy gate. |
| `ignore-unfixed` | `true` | Don't fail on vulnerabilities with no fix yet. They're still reported, in the job summary and the SBOM. |
| `trivyignores` | — | Comma-separated `.trivyignore` files in your repository. Empty: Trivy reads `.trivyignore` at the root if there is one. Setting this replaces that default, and a listed file that's missing fails the scan. |
| `policies` | — | Your Kyverno policy files or directories, one per line, relative to the repository root, checked on top of the organization defaults. |
| `policy-command` | — | Replace the built-in Kyverno check with your own command (see [Policy checks](#policy-checks)). |

Outputs: `version`, `image` (`repo@sha256:…`) and `chart`
(`oci://repo/charts/name:version@sha256:…`), for a deploy job of your own.

### More than one image

Each call builds one image from one Dockerfile. For more, call the workflow
once per image, as separate jobs in the same caller:

```yaml
jobs:
  api:
    name: API
    uses: dbowling/experiments/.github/workflows/container-ci.yml@v1
    permissions: &container-permissions
      contents: read
      security-events: write
      id-token: write
      packages: write
    with:
      image: ghcr.io/your-org/your-api
      context: services/api
      helm-chart: deploy/helm/your-api
      publish: &publish ${{ github.event_name == 'push' }}

  worker:
    name: Worker
    uses: dbowling/experiments/.github/workflows/container-ci.yml@v1
    permissions: *container-permissions
    with:
      image: ghcr.io/your-org/your-worker
      context: services/worker
      dockerfile: services/worker/Dockerfile.worker
      publish: *publish
```

The last part of each `image` (`your-api`, `your-worker`) names that call's
artifacts, build cache and code-scanning categories, so it must differ
between calls. The jobs run in parallel and each has its own checks
(`API / …`, `Worker / …`). Each call also scans the source, the whole
repository by default, so set `source-dir` to each service's folder to avoid
scanning everything twice.

### Helm values contract

The chart must read these three values, and `render-manifests` sets all of
them with `--set-string`:

```yaml
image:
  repository: ttl.sh/gha-ci-hello-68cdf6dc
  tag: ""      # empty: the chart's appVersion
  digest: ""   # sha256:…; when set, the chart renders repository@digest and ignores tag
```

On pull requests the chart is rendered by tag. At publish time it's rendered
and packaged by the pushed digest, so the published chart pins the exact
image that was scanned and signed. See `templates/_helpers.tpl` for the
helper and `values.schema.json` for the check that rejects a malformed digest.

### Kustomize image-name contract

The base names the image by a placeholder, and the overlays map it with an
`images:` entry:

```yaml
# base/cronjob.yaml
          image: gha-ci-hello
# overlays/dev/kustomization.yaml
images:
  - name: gha-ci-hello
    newName: ttl.sh/gha-ci-hello-68cdf6dc
    newTag: 0.1.0-dev
```

Set `kustomize-image-name` to that placeholder. For each overlay,
`render-manifests` runs `kustomize edit set image <placeholder>=<image>`, then
`kustomize build`, then puts the kustomization file back as it was. So the
rendered output points at the image this run built (by digest at publish
time), and your files end the job unchanged.

### Plain manifests

For an environment kept as plain Kubernetes YAML, list its files or
directories in `manifests`, one per line:

```yaml
      manifests: |
        deploy/manifests/staging
        deploy/manifests/prod/cronjob.yaml
      manifests-image-name: your-app
```

Each line becomes one rendered file, `raw-<file or directory name>.yaml`
(here `raw-staging.yaml` and `raw-cronjob.yaml`), checked and published like
the Helm and Kustomize output.

- **Directories:** a directory's `.yaml` and `.yml` files are joined in name
  order, as `kubectl apply -f <dir>` would apply them, so number them when
  order matters (`01-namespace.yaml`). Subdirectories aren't read, so list
  each environment on its own line.
- **The image:** name your own image with a placeholder, as the Kustomize
  base does, and set `manifests-image-name` to it. Every `image:` with that
  name, alone or with a `:tag` or `@digest`, becomes the image this run
  built: by tag on pull requests, by digest at publish. Other images, such as
  a sidecar, stay as written, and your files aren't changed.
- **Without a placeholder,** leave `manifests-image-name` empty and the files
  are checked exactly as written; an untagged image then fails the
  organization's no-`:latest` policy. A placeholder that matches no image
  gives a warning.

This repository's example is [`gha-ci/deploy/raw/staging/`](deploy/raw/staging/).

### Rendered files

The rendered files are `helm.yaml`, `kustomize-<overlay folder>.yaml` and
`raw-<name>.yaml`, so overlay folder names must differ from each other, and
so must manifest names. Next to them, `manifests.json` lists each file with
where it came from:

```json
[
  {"file": "helm.yaml", "source": "helm", "path": "gha-ci/deploy/helm/gha-ci-hello"},
  {"file": "kustomize-dev.yaml", "source": "kustomize", "path": "gha-ci/deploy/kustomize/overlays/dev"},
  {"file": "kustomize-prod.yaml", "source": "kustomize", "path": "gha-ci/deploy/kustomize/overlays/prod"},
  {"file": "raw-staging.yaml", "source": "raw", "path": "gha-ci/deploy/raw/staging"}
]
```

## What a run reports

Each job writes a summary to the run's page on GitHub. Only signed-in users
see them, so the ones from the publish run in the screenshot above are copied
here. They were produced by running the same summary steps against that run's
artifacts and published image, so the numbers and digests are the run's own.
Three differences:

- The Kyverno summary names the policy folders as paths in this repository. On
  GitHub the first one is the folder the action was downloaded to.
- The publish summary comes from the current `sign-attest`, which also checks
  the calling repository and prints the SBOM check.
- The headings use the scan jobs' current names. The screenshot shows their
  earlier names, `Scan image (<platform>)` and `Scan source`. The run also
  predates plain manifests, so it checks three rendered files, not four.

`docker/build-push-action` adds a build summary of its own, which isn't
copied here.

<details><summary><b>Build</b></summary>

### Image `sha256:a0d418a2db1c6acc937ac4a77ce1507348a7b98611d3e732cb19093b6374936b`

| Platform | Manifest | Compressed size |
| --- | --- | ---: |
| `linux/amd64` | `sha256:cea0eced7fc2…` | 52.6 MiB |
| `linux/arm64` | `sha256:81e1f7164151…` | 53.2 MiB |

</details>
<details><summary><b>Scan image for CVEs and secrets (linux/amd64)</b></summary>

### Trivy: `image-linux-amd64`

| Findings | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 0 | 47 | 59 | 70 | 16 |
| Actionable (excludes vulnerabilities with no fix) | 0 | 0 | 0 | 2 | 0 |

Gate (fails on HIGH,CRITICAL, actionable only): pass

</details>
<details><summary><b>Scan image for CVEs and secrets (linux/arm64)</b></summary>

### Trivy: `image-linux-arm64`

| Findings | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 0 | 47 | 59 | 70 | 16 |
| Actionable (excludes vulnerabilities with no fix) | 0 | 0 | 0 | 2 | 0 |

Gate (fails on HIGH,CRITICAL, actionable only): pass

</details>
<details><summary><b>Check manifests</b></summary>

### Trivy: `manifests`

| Findings | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 0 | 0 | 3 | 0 | 0 |
| Actionable (excludes vulnerabilities with no fix) | 0 | 0 | 3 | 0 | 0 |

Gate (fails on HIGH,CRITICAL, actionable only): pass

### Kyverno policy check

Policies: `.github/actions/policy-check/policies` `gha-ci/policies` 

<details><summary><code>helm.yaml</code>: pass</summary>

```

Applying 5 policy rule(s) to 3 resource(s)...

pass: 5, fail: 0, warn: 0, error: 0, skip: 0 
```
</details>

<details><summary><code>kustomize-dev.yaml</code>: pass</summary>

```

Applying 5 policy rule(s) to 4 resource(s)...

pass: 5, fail: 0, warn: 0, error: 0, skip: 0 
```
</details>

<details><summary><code>kustomize-prod.yaml</code>: pass</summary>

```

Applying 5 policy rule(s) to 4 resource(s)...

pass: 5, fail: 0, warn: 0, error: 0, skip: 0 
```
</details>

</details>
<details><summary><b>Scan source for CVEs and secrets</b></summary>

### Trivy: `source`

| Findings | Critical | High | Medium | Low | Unknown |
| --- | ---: | ---: | ---: | ---: | ---: |
| All | 0 | 0 | 0 | 0 | 0 |
| Actionable (excludes vulnerabilities with no fix) | 0 | 0 | 0 | 0 | 0 |

Gate (fails on HIGH,CRITICAL, actionable only): pass

</details>
<details><summary><b>Publish, sign and attest</b></summary>

### Signed `ttl.sh/gha-ci-hello-68cdf6dc@sha256:a0d418a2db1c6acc937ac4a77ce1507348a7b98611d3e732cb19093b6374936b`

Verify it with:

```sh
cosign verify \
  --certificate-identity 'https://github.com/dbowling/experiments/.github/workflows/container-ci.yml@refs/heads/claude/funny-planck-gt8ez9' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-repository dbowling/experiments \
  ttl.sh/gha-ci-hello-68cdf6dc@sha256:a0d418a2db1c6acc937ac4a77ce1507348a7b98611d3e732cb19093b6374936b

# The SBOMs are attested on each platform manifest:
for d in sha256:cea0eced7fc28c7a19478c15c644d9c8117adfc29165bf926a40afc1f3ddd630 sha256:81e1f7164151e4c80cb41860564bb438185ef53a813ab8980cdedd68736812ff; do
  cosign verify-attestation --type cyclonedx \
    --certificate-identity 'https://github.com/dbowling/experiments/.github/workflows/container-ci.yml@refs/heads/claude/funny-planck-gt8ez9' \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com \
    --certificate-github-workflow-repository dbowling/experiments \
    "ttl.sh/gha-ci-hello-68cdf6dc@$d" | jq -r .payload | base64 -d | jq '.predicate.components | length'
done
```

### Signed `ttl.sh/gha-ci-hello-68cdf6dc/charts/gha-ci-hello@sha256:9f9159caa7a8f6f7f7b52241ecdfa0da71d2a28fc9c916cdbefb43683100a480`

Verify it with:

```sh
cosign verify \
  --certificate-identity 'https://github.com/dbowling/experiments/.github/workflows/container-ci.yml@refs/heads/claude/funny-planck-gt8ez9' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-github-workflow-repository dbowling/experiments \
  ttl.sh/gha-ci-hello-68cdf6dc/charts/gha-ci-hello@sha256:9f9159caa7a8f6f7f7b52241ecdfa0da71d2a28fc9c916cdbefb43683100a480
```

### Published

- Image: `ttl.sh/gha-ci-hello-68cdf6dc@sha256:a0d418a2db1c6acc937ac4a77ce1507348a7b98611d3e732cb19093b6374936b` (tag `0.0.0-g466fed4`)
- Chart: `oci://ttl.sh/gha-ci-hello-68cdf6dc/charts/gha-ci-hello:0.0.0-g466fed4@sha256:9f9159caa7a8f6f7f7b52241ecdfa0da71d2a28fc9c916cdbefb43683100a480`
- Signed by: `https://github.com/dbowling/experiments/.github/workflows/container-ci.yml@refs/heads/claude/funny-planck-gt8ez9`
- ttl.sh deletes the image, chart and signatures after 24 hours.

</details>

Reading them:

- **The image scans** find 192 issues in the Debian base, and only two of them
  have a fix: CVE-2026-135901 (LOW), in Debian's `login.defs` and `passwd`.
  None of the 47 HIGH findings has a fix yet, so the gate passes. Without
  `ignore-unfixed`, no build on this base could pass (see
  [LESSONS.md](LESSONS.md#python-image)).
- **The three MEDIUM manifest findings** are KSV-0125, one per rendered file:
  ttl.sh isn't a trusted registry. With a real registry they go away.
- **The signer** is `…/container-ci.yml@refs/heads/<branch>` because this
  repository calls the shared workflow with `$/`, which uses the running
  branch. A caller using `@v1` gets `@refs/tags/v1`.

## What publishing produces

The image is pushed to `<image>:<version>`; on ttl.sh it expires after 24
hours. Then:

- **Signatures** on the multi-arch index and on each platform manifest
  (`cosign sign --recursive`).
- **One CycloneDX SBOM per platform**, made by Trivy from the exact bytes that
  were scanned, attached as a signed in-toto attestation (`cosign attest
  --type cyclonedx`).
- **The Helm chart**, packaged by digest, pushed to `oci://<image>/charts`
  and signed.
- **A `<app>-release` artifact** with the rendered manifests (by digest),
  their `manifests.json` index and the chart package, and a job summary with the verify commands filled in.
  The SBOMs and scan reports are in the `<app>-scan-image-<platform>`
  artifacts.

Signing is keyless: the certificate says *which workflow* signed, so there is
no key to rotate or leak. Its identity is the **shared workflow**, not your
caller, because that's where the signing step runs. The repository that ran
it is recorded too, so check both:

```bash
IMAGE=ttl.sh/gha-ci-hello-68cdf6dc@sha256:<index digest>
SIGNER='^https://github\.com/dbowling/experiments/\.github/workflows/container-ci\.yml@'

cosign verify "$IMAGE" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp "$SIGNER" \
  --certificate-github-workflow-repository <owner>/<your repo>

# SBOMs are attached to each platform manifest, not the index:
crane manifest "$IMAGE" | jq -r '.manifests[] | select(.platform.os != "unknown") | .digest'
cosign verify-attestation ttl.sh/gha-ci-hello-68cdf6dc@sha256:<platform digest> \
  --type cyclonedx \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp "$SIGNER" \
  --certificate-github-workflow-repository <owner>/<your repo> \
  | jq -r .payload | base64 -d | jq '.predicate.components | length'

# The chart:
cosign verify ttl.sh/gha-ci-hello-68cdf6dc/charts/gha-ci-hello:<version> \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp "$SIGNER" \
  --certificate-github-workflow-repository <owner>/<your repo>
helm pull oci://ttl.sh/gha-ci-hello-68cdf6dc/charts/gha-ci-hello --version <version>
```

To accept only one release of the shared workflow, use
`--certificate-identity` with the exact ref, such as
`https://github.com/dbowling/experiments/.github/workflows/container-ci.yml@refs/tags/v1`.
A Kyverno `ImageValidatingPolicy` in the cluster can check the same identity
at admission.

## Policy checks

Every rendered file (`helm.yaml`, `kustomize-dev.yaml`, `kustomize-prod.yaml`,
`raw-staging.yaml`) goes through two checks:

1. `trivy config`, which runs Trivy's built-in Kubernetes misconfiguration
   checks, with the same fail-on gate as the image scan.
2. `policy-check`, which runs Kyverno with:
   - the organization defaults in
     [`.github/actions/policy-check/policies/`](../.github/actions/policy-check/policies/):
     restricted container security, resource requests and limits, no `:latest`,
     standard labels;
   - plus your own policies from the `policies` input; this repository adds
     [`gha-ci/policies/cronjob-guardrails.yaml`](policies/cronjob-guardrails.yaml).

The policies are Kyverno `ValidatingPolicy` resources (CEL). The
`ClusterPolicy` kind no longer runs in Kyverno 1.20 (see
[LESSONS.md](LESSONS.md#kyverno)). Each file is checked on its own, because
each is one cluster's worth of resources.

**Swapping in your own tool.** The Kyverno step is a working placeholder for a
team-owned CLI. When the uv tool that wraps Kyverno and loads your defaults
exists, either:

- set it per repository through the `policy-command` input. To pass each
  file's origin to the tool, read `manifests.json`:

  ```yaml
  policy-command: |
    # One check per rendered file. `< /dev/null` stops the tool from reading
    # the rest of the list.
    jq -r '.[] | [.file, .source, .path] | @tsv' "$MANIFESTS_INDEX" |
    while IFS=$'\t' read -r file source path; do
      uvx --from git+https://github.com/your-org/policy-wrapper@v1 \
        policy-wrapper check --source "$source" --from "$path" \
        "$MANIFESTS_DIR/$file" < /dev/null
    done
  ```

- or, better, put that command in `policy-check/action.yml` as its default, so
  every repository picks it up through `@v1` without a change.

The command runs with Kyverno and uv on `PATH`. It gets these variables:

- `MANIFESTS_DIR`: the rendered files;
- `MANIFESTS_INDEX`: `MANIFESTS_DIR/manifests.json`, listing each file with
  its source (`helm`, `kustomize` or `raw`) and the path it came from;
- `POLICY_PATHS`: one path per line, the organization defaults first;
- `DEFAULT_POLICIES_DIR`.

A non-zero exit fails the check.

## Customizing the Trivy step

The `trivy-scan` action wraps `aquasecurity/trivy-action` rather than calling
it directly, so the owners of the shared workflow can change Trivy's behaviour
everywhere at once:

- pin or bump Trivy (`trivy-version`; see the
  [supply-chain note](LESSONS.md#trivy));
- add steps under the marked *Organization-specific steps* comment, such as
  sending the JSON report to a vulnerability tracker. Those steps run in every
  caller's next run. A commented-out example sends the SBOM to an internal
  service, authenticated with the job's GitHub OIDC token;
- change the gate: the step summary shows all findings and the actionable
  ones (those with a fix).

Per repository, use `fail-on`, `ignore-unfixed` and `trivyignores`.

Each scan uploads its SARIF to code scanning under its own category:
`trivy-<app>-image-<platform>`, `trivy-<app>-manifests` and
`trivy-<app>-source`, where `<app>` is the last part of `image`. A new upload
replaces the results with the same category, so two images in one repository
keep separate results. Fork pull requests skip the upload, because their
token can't write security events.

## Multi-arch builds

### Today: QEMU on one runner

The `build` job runs on one `ubuntu-24.04` runner. It builds every platform in
`platforms` with buildx, emulating arm64 through QEMU, and exports a single
multi-arch OCI layout. Every later job uses that layout: scans per platform,
smoke tests per platform (also under QEMU), and the push. So what's published
is byte for byte what was scanned.

QEMU fits a template for any language. It needs no cross-compiling, so one
Dockerfile works for Python, Node, Java or Go, and callers need no special
runners. The cost is speed. Emulated arm64 is several times slower, which
matters when the build compiles native code. In this example it doesn't:
`uv sync` installs prebuilt wheels.

### Future state: native runners, with the same settings

Callers set *what* to build (`platforms`), never *where*. So the shared
workflow can move to native runners in a `v1.x` release, and no caller
changes a line:

1. **Map platforms to runners in `meta`.** Add an optional input with a
   default, so existing callers don't need it:

   ```yaml
   runners:
     description: JSON map of platform to runner label.
     type: string
     default: '{"linux/amd64": "ubuntu-24.04", "linux/arm64": "ubuntu-24.04-arm"}'
   ```

   `meta` already outputs `platforms` as `[{platform, slug, digest}]` for the
   scan matrix. It would also output a `build-matrix` of
   `[{platform, slug, runner}]`. A platform missing from the map falls back to
   `ubuntu-24.04` with QEMU, so `linux/s390x` keeps working.
2. **Make `build` a matrix job**, with
   `strategy.matrix.include: ${{ fromJSON(needs.meta.outputs.build-matrix) }}`
   and `runs-on: ${{ matrix.runner }}`. Each job builds one platform natively
   into its own OCI layout and runs the smoke test natively. It uploads
   `<app>-image-<slug>`, with a buildx cache scoped per platform.
3. **Add an `assemble` job.** It downloads the per-platform layouts and merges
   them into one multi-arch layout: blobs copied, plus a new image index that
   lists each platform manifest. It uploads that as `<app>-image`, the
   artifact name and shape that `scan-image` and `publish` use today, so they
   don't change. The merge is a short jq script; `crane index append` needs a
   registry, and PR runs publish nothing.
4. **Release it as `v1.x`.** The inputs, outputs and artifacts stay the same.

Things to check first:

- Hosted arm64 Linux runners (`ubuntu-24.04-arm`) are free for public
  repositories. For private ones, check what your plan includes, or point
  the map at larger or self-hosted runner labels.
- A self-hosted runner needs Docker with buildx, and the `yq` and `jq` that
  the actions expect (see [LESSONS.md](LESSONS.md#tooling)).

## Running it locally

```bash
cd gha-ci/app
uv sync --locked && uv run pytest
uv run hello --name you --verbose

docker buildx build --platform linux/amd64 --load -t gha-ci-hello:dev .
docker run --rm gha-ci-hello:dev --verbose

# The image as CI scans it (an OCI layout directory, not a tarball):
docker buildx build --platform linux/amd64 --output type=oci,dest=/tmp/layout,tar=false .
trivy image --input /tmp/layout --ignore-unfixed --severity HIGH,CRITICAL

cd ../deploy
helm lint --strict helm/gha-ci-hello
helm template demo helm/gha-ci-hello > /tmp/helm.yaml
kustomize build kustomize/overlays/dev > /tmp/kustomize-dev.yaml
trivy config /tmp/helm.yaml
kyverno apply ../../.github/actions/policy-check/policies ../policies --resource /tmp/helm.yaml
```

## Releasing the shared workflow

Callers on `@v1` get whatever `v1` points at, so move it on purpose:

```bash
git tag -a v1.2.0 -m "container-ci v1.2.0" <commit on main>
git tag -f v1 v1.2.0^{}
git push origin v1.2.0 && git push --force origin v1
```

- A change that needs callers to edit their file (a renamed input, a new
  required permission) is `v2`.
- Protect `v*` tags with a ruleset, so only the owners can move them.
- Signatures name the ref the caller used (`@refs/tags/v1`, or the SHA), so
  policies that check an exact identity need updating when you release.

## Limits

- **github.com only.** The workflow needs `job.workflow_ref`, to name the
  signer, and `uses: $/…`, to find its own actions. GitHub Enterprise Server
  doesn't have them yet.
- **ttl.sh deletes images**, after 24 hours by default. It's a stand-in
  registry for the demo. Signatures and attestations stored next to the image
  go with it, but their Rekor log entries are public and permanent.
- **Fork pull requests** build and scan but can't upload SARIF. They never
  publish.
- **Workflow templates** need an organization's `.github` repository.
  Personal accounts have to copy the file by hand.
