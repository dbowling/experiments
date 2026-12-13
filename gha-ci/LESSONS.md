# Lessons

These came up while building gha-ci. Most were checked with a local run (Trivy
0.77.0, Syft 1.46.0, cosign 3.1.6, Kyverno 1.20.0, Helm 4.3.3, Kustomize
5.8.3, crane 0.22.1), and some in CI. Where a point is inferred rather than
tested, it says so.

- [SBOMs and what scanners can't see](#sbom)
- [Trivy](#trivy)
- [The official Python image](#python-image)
- [Multi-arch](#multi-arch)
- [Pushing and signing](#signing)
- [Registry](#registry)
- [Kyverno](#kyverno)
- [Reusable workflows](#reusable-workflows)
- [Tooling](#tooling)

<a id="sbom"></a>
## SBOMs and what scanners can't see

### The options, and why Trivy + `cosign attest`

| Option | How | For | Against |
|---|---|---|---|
| **Trivy + `cosign attest`** (used here) | Trivy writes a CycloneDX SBOM for each platform; `cosign attest --type cyclonedx` signs it and stores it next to that platform's manifest. | No extra tool. The SBOM comes from the same scan as the gate. It's signed, so `cosign verify-attestation` and Kyverno can check it at admission. | Lists only software with package records (see below). |
| BuildKit `sbom: true` | BuildKit's Syft-based scanner stores an SPDX SBOM in the image index, as `unknown/unknown` entries. | No extra steps. Can see builder stages and the build context. | Not a cosign attestation, so cosign and Kyverno can't verify it. SPDX only. The extra index entries confuse some tools. |
| Syft + `cosign attest` | As the first option, with Syft making the SBOM. | The most complete inventory (it finds the JRE below). | One more tool to pin. Trivy's gate doesn't check what only Syft lists, so the SBOM promises more than the gate checks. |

The SBOM is made from the exact bytes that were scanned and then pushed, one
per platform, because the arm64 image's packages aren't the amd64 image's.

### A runtime unpacked from an archive is invisible

The test: unpack the Temurin 21.0.13.1 JRE tarball into `/opt/java` (as a
`curl | tar` Dockerfile step would) and drop `log4j-core-2.14.1.jar` into
`/app/lib` for contrast.

| | Trivy 0.77.0 | Syft 1.46.0 |
|---|---|---|
| The JRE itself | **not listed** | `openjdk 21.0.13.1+2-LTS` (from the JRE's `release` file), as `pkg:generic/oracle/openjdk` with a CPE |
| `jrt-fs.jar`, inside the JRE | not listed | listed |
| log4j-core 2.14.1 | listed: 2 CRITICAL, 1 HIGH, 5 MEDIUM | listed |

Trivy scanning Syft's SBOM still dropped the JRE: it has no vulnerability
data for a `pkg:generic` package. So:

- **The archive format doesn't matter.** Scanners read the unpacked files, not
  the `.tar.gz` or `.rar`.
- **JARs are found** by both, because they carry Maven metadata.
- **A hand-installed runtime is a blind spot** for the gate. Syft can list it.
  A CPE-matching scanner such as Grype might then report its CVEs; we didn't
  test that, and CPE matches tend to be noisy.
- **The rule for Dockerfiles using this template:** install runtimes from OS
  packages, or start from an image that includes them (`eclipse-temurin`,
  `cgr.dev/chainguard/jre`, and the official `python` image used here). If
  something must be downloaded, pin it with a checksum and a version that
  Renovate can bump, and track its advisories yourself.

<a id="trivy"></a>
## Trivy

- **Scan the layout, not the daemon.** The build exports an OCI layout
  *directory* (`type=oci,dest=…,tar=false`) and Trivy scans it with
  `--input`. `--input` with an OCI tarball failed.
- **`--platform` is ignored for a local layout.** Trivy scans the first image
  in a multi-platform layout, whatever `--platform` says. Before each
  per-platform scan, the workflow writes a small layout whose `index.json`
  points at that platform's manifest and whose `blobs` link to the full
  layout. The digests are unchanged, so the SBOM and SARIF name the real
  platform digest.
- **`trivy convert` has no `--ignore-unfixed`.** It takes `--severity` and
  `--exit-code`, but not that. So the action scans once to JSON and builds an
  "actionable" report with jq (vulnerabilities with `Status == "fixed"`, plus
  every secret and failed misconfiguration). The gate, the SARIF and the
  table all come from that one scan.
- **Pin it.** A scanner runs with the job's token and sees the code, so a
  floating tag is a risk. Here `trivy-action` is pinned by commit SHA and
  Trivy by version in one place, the `trivy-scan` action, so a bump is one
  reviewed change for every repository.
- **"Cache save failed" is harmless.** When two Trivy jobs start together
  with an empty cache, both try to save the Trivy binary under the same key,
  and one gets a warning annotation. It happens only on a branch's first run,
  or after a Trivy version bump.
- **Fork pull requests can't upload SARIF**: their token has no
  `security-events: write`. The upload step is skipped for them, and the gate
  still runs.
- **`.trivyignore` at the root is already the default.** Trivy reads it from
  the working directory when it exists and carries on when it doesn't. Setting
  `trivy-action`'s `trivyignores` input replaces that default, and a listed
  file that's missing fails the step ("cannot find ignorefile"). So the input
  stays empty unless a repository needs other files.
- **One SARIF category per scan and image.** A new upload replaces earlier
  results with the same category on the same ref. With two images in one
  repository, `trivy-image-linux-amd64` from one would wipe the other's, so
  the categories include the image name.

<a id="python-image"></a>
## The official Python image

- **pip in the image fails the gate.** `python:3.14-slim` ships pip, and pip
  vendors setuptools 70.3.0, which has a fixable HIGH (CVE-2025-47273). The app
  doesn't need pip at runtime, so the runtime stage uninstalls it (and
  `ensurepip`). After that, the only fixable findings were two LOWs.
- **The Debian base has many unfixed findings** (192 in all at the time of
  writing, 47 HIGH). With `ignore-unfixed` they're reported but don't fail
  the build. Turning it off means no build passes on a Debian base, so it's
  the default, with the full count in the job summary. A distroless or
  Chainguard base cuts the count.
- **Builder and runtime must use the same Python image.** The virtual
  environment records the interpreter's path and version, so a venv built on
  3.14.11 doesn't run on 3.13 or under a different path. Both stages use the
  same tag and digest, and Renovate bumps them together.
- **uv in Docker.** Use the cache and bind mounts, and run
  `uv sync --no-install-project` first, so a source change doesn't reinstall
  dependencies. `--no-editable` copies the project into the venv, so the
  runtime stage needs only `/app/.venv`. `UV_PYTHON_DOWNLOADS=never` makes uv
  use the image's Python rather than download its own.
- **The official images' `unknown/unknown` entries.** The Python and uv
  images carry BuildKit attestation manifests in their indexes. Any tool that
  walks an index should skip platforms whose `os` is `unknown`. The workflow
  does that.

<a id="multi-arch"></a>
## Multi-arch

| Approach | For | Against |
|---|---|---|
| **QEMU on one runner** (used here) | Any Dockerfile works unchanged. One job, so "scan before push" is simple. | Emulated steps are slow. Here they take seconds (prebuilt wheels), but projects that compile C extensions can be 5–20× slower. |
| Cross-building in the Dockerfile | Fastest. | Each team restructures its own Dockerfile, in a language-specific way. Python barely allows it: `uv sync` must install the target's wheels and build a venv for the target interpreter. |
| Native runners | Any Dockerfile, at native speed. | More jobs and a merge step. Runner labels differ between hosted, larger and self-hosted runners. |

The deciding point is that callers only say *what* to build. The README's
[future-state section](README.md#future-state-native-runners-with-the-same-settings)
shows how the shared workflow can move to native runners without any caller
changing a line. Native runners don't need a registry for the per-platform
images, even on pull requests: the jobs already pass OCI layouts as artifacts,
so a merge job can assemble the index without one.

The smoke test runs each platform's image with `docker run`. To get it into
the daemon, the build step loads each platform from the build cache. Those are
the same layers, but the smoke test isn't run on the layout's own bytes. Trivy
and the push use the layout.

<a id="signing"></a>
## Pushing and signing

- **Push the bytes you scanned.** The build doesn't push. `crane push` sends
  the scanned layout, and the workflow checks the pushed digest equals the
  built one. `crane push` *without* `--index` keeps the index digest; with
  `--index` it wraps the image in a new index with a different digest.
- **BuildKit's own provenance and SBOM are off** (`provenance: false`,
  `sbom: false`). They'd add unsigned `unknown/unknown` entries and change
  the index. The signed SBOM attestations replace them.
- **`--recursive`** signs the index and every platform manifest, so
  `cosign verify` works on whichever digest a node pulls.
- **The signer is the shared workflow, not the caller.** With a reusable
  workflow, the certificate's identity is the called workflow's
  `job_workflow_ref` (for example
  `…/experiments/.github/workflows/container-ci.yml@refs/tags/v1`). The
  calling repository is in another certificate field. Verify both:
  `--certificate-identity` (or `-regexp`) together with
  `--certificate-github-workflow-repository`. Checking only the identity
  would accept an image signed by *any* repository that calls the shared
  workflow.
- **Rekor entries are public and permanent.** Keyless signing records the
  repository, workflow and ref in the public transparency log. That's fine
  for a public repository. For a private one, it reveals those names; use a
  private Sigstore instance or key-based signing if that matters.
- **Testing cosign locally without Rekor.** In key mode, cosign 3 needs
  `--use-signing-config=false` next to `--tlog-upload=false`.

<a id="registry"></a>
## Registry

- **ttl.sh deletes images after 24 hours** unless the tag is a duration
  (`:1h`, up to `:24h`). The workflow tags by version, so the default applies.
  Signatures and attestations are stored in the same repository (cosign 3
  uses OCI referrers, falling back to `sha256-<digest>` tags), so they go
  too.
- **Helm 4 `push`** prints `Pushed: <ref>` and `Digest: sha256:…`. The
  workflow reads both, then signs the chart by digest.
- **Kustomize and Helm by digest.** On pull requests the manifests are
  rendered by tag. At publish time they're rendered again, and the chart is
  packaged, by the pushed digest. A malformed digest is rejected by the
  chart's `values.schema.json`.

<a id="kyverno"></a>
## Kyverno

- **Kyverno 1.20 no longer runs `ClusterPolicy`.** The `kyverno.io/v1`
  kinds were removed from execution. The policies here are
  `policies.kyverno.io/v1` `ValidatingPolicy` (CEL), with
  `autogen.podControllers` so a pod rule also checks CronJobs and
  Deployments.
- **CEL optional fields** (`c.?securityContext.?runAsNonRoot.orValue(false)`)
  keep a missing field from being an evaluation error, so the policy fails
  with its own message.
- **One file per `kyverno apply`.** The CLI panicked (its fake client
  reported "already exists") when two rendered files containing the same
  resource were applied together. Each rendered file is one cluster's worth
  of resources anyway, so the action applies them one at a time.
- `kyverno apply` exits 1 when a policy fails. That's all the gate needs.
- **Policies from a GitHub URL need `--git-branch`.** `kyverno apply
  https://github.com/<owner>/<repo>/<path> --git-branch <ref>` loads them
  from a public repository. Without `--git-branch`, the CLI takes the rest of
  the URL path as the branch and fails ("couldn't find remote ref
  refs/heads/<path>"). A private repository needs a token, so fetching with a
  checkout step is simpler there.

<a id="reusable-workflows"></a>
## Reusable workflows

- **`uses: ./…` in a reusable workflow looks in the caller's workspace**,
  not the shared repository. The fix used to be a second checkout of the
  shared repository at the right ref, which needs that ref. GitHub's
  self-repository syntax, `uses: $/.github/actions/…`, resolves to the
  workflow's own repository at the running commit, with no checkout. It was
  announced in July 2026 and needs runner 2.336.0 or later. The run log
  shows `uses: $/.github/actions/policy-check` as
  `dbowling/experiments/.github/actions/policy-check@<full commit sha>`: the
  runner fetches it like any remote action, pinned to the commit that's
  running. So a caller in another repository should get this repository's
  actions too, but that case isn't tested here.
- **`with:` can't read `env`.** So the caller names each setting once with a
  YAML anchor and reuses it under `with:`. GitHub has supported anchors and
  aliases since September 2025. Merge keys (`<<:`) aren't supported.
- **The caller grants permissions.** The called workflow can only narrow
  them, so the caller's `permissions:` block is part of the copy/paste.
- **`job.workflow_ref`, `job.workflow_sha` and friends** give the shared
  workflow its own ref, which is what the signer identity needs. They're on
  github.com, not GitHub Enterprise Server.
- **Workflow templates** need an organization's `.github` repository and a
  `.properties.json` file. `$default-branch` is filled in only by the
  template picker.
- **Validate `version` before Helm sees it.** Helm accepts versions that
  aren't SemVer (`1.2`, `2026.01.05`) and rejects some that the image tag
  would allow (`1.2.3-01`: "version segment starts with 0"), and a tag can't
  hold `+`. The `meta` job drops a leading `v` and accepts only three numbers
  with an optional SemVer prerelease, so a bad version fails in seconds,
  before the build.
- **`set -o pipefail` and `| head`.** `kyverno version | head -1` failed in CI
  with exit 141 (SIGPIPE) but not locally: `head` exits early, and pipefail
  turns that into a failure. Use `sed -n 1p`, which reads all of its input.

<a id="tooling"></a>
## Tooling

- **Linters lag new syntax.** actionlint 1.7.12 doesn't know
  `job.workflow_ref` or `$/`. `.github/actionlint.yaml` silences exactly
  those messages. zizmor 1.33.1 knows `$/` and recommends it; it flags `@v1`
  tags as unpinned, which is expected for the template.
- **Don't write to `GITHUB_PATH` from a composite action.** zizmor flags it:
  it changes `PATH` for every later step in the caller's job. The actions
  install tools into `$RUNNER_TEMP/bin` and call them by path.
- **There are two `yq`s.** The Go one (mikefarah) and a Python jq wrapper
  share the name; Ubuntu's `apt install yq` gives the Python one. Their syntax
  differs. GitHub's hosted images have mikefarah's. The `render-manifests`
  action checks for it, so a self-hosted runner fails with a clear message.
- **Renovate bumps a pinned version, not its checksum.** Its built-in managers
  cover SHA-pinned actions (composite actions included), base image digests
  and `uv.lock`. For the tools the actions download, a `# renovate:` comment
  and a regex manager let it propose the new version, but it can't compute
  the new checksums: the hosted app has no step that downloads the release
  (`postUpgradeTasks` only runs on a self-hosted Renovate). So those pull
  requests fail until someone pastes the checksums in. That's a feature: the
  failing check is what makes a person look at the new binary.
- **Renovate's github-actions manager reads some action inputs.** It sees
  `setup-uv`'s `version`, `cosign-installer`'s `cosign-release` and
  `trivy-action`'s `version` as dependencies, but here their values are
  expressions (`${{ inputs.… }}`), which it can't update. The `# renovate:`
  comments on the inputs' defaults cover them instead.
- **Renovate reads only one config file.** It stops at the first of
  `renovate.json`, `renovate.json5`, `.github/renovate.json`, … that it finds,
  so a second config elsewhere in the repository is ignored. Keep one, at
  the root.
- **`renovate --platform=local` reads files from git.** An uncommitted config
  isn't found. To test one, pass it with `RENOVATE_CONFIG_FILE` and
  `--dry-run=extract`, which lists every dependency it would track without a
  token. Renovate needs Node 24 or later.
