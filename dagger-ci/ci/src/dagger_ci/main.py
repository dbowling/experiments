import asyncio
import dataclasses
import datetime
import json
import re
import shlex
from collections.abc import Awaitable
from typing import Annotated

import dagger
from dagger import DefaultPath, Doc, Ignore, dag, function, object_type

# --- Pinned toolchain ------------------------------------------------------
# Every image is pinned by digest as standard practice: builds are
# reproducible, and a tag moved upstream can't change what runs.
# To bump one: docker buildx imagetools inspect <image>:<tag>
GO_IMAGE = (
    "cgr.dev/chainguard/go:latest"
    "@sha256:e59714dea557f493fcf96a6729226a71b14d86c26d4e85de6a3bd18281919fe4"
)
BASE_IMAGE = (
    "cgr.dev/chainguard/static:latest"
    "@sha256:9616212efb30553fb3426d2ce6dc82ff0c0199b209052683a76401331b654b80"
)
CURL_IMAGE = (
    "cgr.dev/chainguard/curl:latest"
    "@sha256:1318b9a6b5054f1f679d498575bf5a9acd01d23ec8a4c5148d68e45c952fa71e"
)
HELM_IMAGE = (
    "alpine/helm:4.3.3"
    "@sha256:7a67b35df96f2ebc295072d4748a82853224c8ea70eed5aaddc107482d0589ba"
)
KUSTOMIZE_IMAGE = (
    "registry.k8s.io/kustomize/kustomize:v5.8.3"
    "@sha256:429eda4a1c76a7de458d0c4ca3ded9b5d764899ff6bdaeccc1d98b1b6ee873e4"
)
TRIVY_IMAGE = (
    "aquasec/trivy:0.77.0"
    "@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
)
COSIGN_IMAGE = (
    "cgr.dev/chainguard/cosign:latest"
    "@sha256:cf9b5fc23251cd174fabeb88f3b5e7281248e79f614b43b98dc8101e24eb5303"
)
CRANE_IMAGE = (
    "cgr.dev/chainguard/crane:latest"
    "@sha256:76979879177e130da8675d2f854d7be9a28a51557cb574035fa8a69c2b02a62c"
)
# Renovate (renovate.json at the repo root) finds every "<image>:<tag>"
# "@sha256:<digest>" pair above and opens a PR when either changes.

# --- What we build ---------------------------------------------------------
# The name used for the binary's image, the Helm chart and the Kubernetes
# objects. The Kustomize overlays also use it as the image placeholder that
# `kustomize edit set image` replaces.
APP = "dagger-ci-hello"
# Platforms in the multi-arch image. Both are cross-compiled on whatever the
# engine runs on, so adding one only needs Go to support it.
PLATFORMS = [dagger.Platform("linux/amd64"), dagger.Platform("linux/arm64")]
# Kustomize overlays under deploy/kustomize/overlays to render and scan.
OVERLAYS = ["dev", "prod"]
# Chainguard's `nonroot` user and group. The manifests set the same IDs.
NONROOT = "65532:65532"
# Port the app listens on inside the container (unprivileged, above 1024).
PORT = 8080

# --- Scanning and signing ----------------------------------------------------
# Trivy's severity levels, highest first. The summary table uses this order.
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
# Issuer of GitHub Actions OIDC tokens; keyless signatures must come from it.
GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
# The only workflow whose keyless signatures verification accepts.
SIGNING_WORKFLOW = ".github/workflows/dagger-ci.yml"
# How long one push to a registry (the image, the chart, or the signatures)
# may take. A stalled registry then fails the run with an error that names
# it, instead of hanging until the CI job's own timeout.
PUSH_TIMEOUT_MINUTES = 10

# The image references this pipeline accepts. Every reference is checked here
# before it reaches sed, kustomize or a registry, so a malformed or hostile
# value fails early instead of being interpolated into a command.
#   ttl.sh/dagger-ci-hello-5c0f9e7a:0.1.0-dev
#   172.30.0.10:5443/dagger-ci-hello@sha256:9a94...
REF_PATTERN = re.compile(
    r"""
    ^
    [a-z0-9.\-]+               # registry host, e.g. ttl.sh or cgr.dev
    (:[0-9]+)?                 # optional registry port, e.g. :5000
    (/[a-z0-9._\-]+)+          # repository path, one or more /segments
    (:[\w.\-]+)?               # optional tag, e.g. :0.1.0-g31b25ca
    (@sha256:[a-f0-9]{64})?    # optional digest; wins over the tag when both are set
    $
    """,
    re.VERBOSE,
)


@dataclasses.dataclass
class ScanResult:
    """What one Trivy scan found, and whether it breaks the gate."""

    name: str
    counts: dict[str, int]
    blocking: list[str]
    report: dagger.File
    table: str

    @property
    def passed(self) -> bool:
        return not self.blocking


@dataclasses.dataclass
class Published:
    """Where a publish put things, and how to check its signatures."""

    image_ref: str
    chart_ref: str
    signed_with: str
    # (what it checks, shell command) pairs, in the order the pipeline ran them.
    verify_commands: list[tuple[str, str]]
    # Key mode only: the public key is exported to dist/signing/cosign.pub.
    public_key_exported: bool = False


@dataclasses.dataclass
class Signer:
    """A cosign container plus the flags that sign and verify with it."""

    ctr: dagger.Container
    mode: str
    sign_args: list[str]
    verify_args: list[str]
    public_key: dagger.File | None = None


@object_type
class DaggerCi:
    """Build, test, bundle, scan and publish the dagger-ci proof of concept.

    The GitHub Actions workflow only calls `ci`; every step is also its own
    function so it can be run from a laptop.
    """

    source: Annotated[
        dagger.Directory,
        Doc("The dagger-ci experiment directory"),
        DefaultPath("."),
        Ignore(["ci", "dist", "**/.venv", "**/__pycache__", "**/.DS_Store"]),
    ]
    app_version: Annotated[
        str, Doc("SemVer stamped into the binary, image tag and Helm chart")
    ] = "0.1.0-dev"
    revision: Annotated[str, Doc("Git commit recorded in the image labels")] = "unknown"
    repository: Annotated[
        str, Doc("GitHub owner/repo: the image's source label and the expected signer")
    ] = "dbowling/experiments"
    image_repo: Annotated[
        str, Doc("Repository to publish to; ttl.sh deletes untimed tags after 1 hour")
    ] = "ttl.sh/dagger-ci-hello-5c0f9e7a"
    fail_on: Annotated[
        str, Doc("Comma-separated severities that fail the security gate")
    ] = "HIGH,CRITICAL"

    # --- Build -----------------------------------------------------------------

    def _go(self) -> dagger.Container:
        return (
            dag.container()
            .from_(GO_IMAGE)
            .with_env_variable("CGO_ENABLED", "0")
            .with_env_variable("GOMODCACHE", "/go/pkg/mod")
            .with_mounted_cache("/go/pkg/mod", dag.cache_volume("dagger-ci-gomod"))
            .with_env_variable("GOCACHE", "/go/build-cache")
            .with_mounted_cache("/go/build-cache", dag.cache_volume("dagger-ci-gobuild"))
            .with_directory("/src", self.source.directory("app"))
            .with_workdir("/src")
        )

    @function
    async def test(self) -> str:
        """Check formatting, vet and run the Go unit tests."""
        return await (
            self._go()
            .with_exec(["sh", "-c", 'test -z "$(gofmt -l .)" || { gofmt -l .; exit 1; }'])
            .with_exec(["go", "vet", "./..."])
            .with_exec(["go", "test", "-count=1", "./..."])
            .stdout()
        )

    @function
    def binary(
        self,
        platform: Annotated[dagger.Platform, Doc("Target platform")] = PLATFORMS[0],
    ) -> dagger.File:
        """Cross-compile a static binary on the engine's own platform (no QEMU)."""
        goos, goarch = str(platform).split("/")[:2]
        return (
            self._go()
            .with_env_variable("GOOS", goos)
            .with_env_variable("GOARCH", goarch)
            .with_exec(
                [
                    "go", "build", "-trimpath", "-buildvcs=false",
                    "-ldflags", f"-s -w -X main.version={self.app_version}",
                    "-o", "/out/hello", ".",
                ]
            )
            .file("/out/hello")
        )

    @function
    def container(
        self,
        platform: Annotated[dagger.Platform, Doc("Target platform")] = PLATFORMS[0],
    ) -> dagger.Container:
        """The runtime image for one platform: Chainguard static plus one binary."""
        labels = {
            "org.opencontainers.image.title": APP,
            "org.opencontainers.image.description": "dagger-ci proof of concept",
            "org.opencontainers.image.version": self.app_version,
            "org.opencontainers.image.revision": self.revision,
            "org.opencontainers.image.source": f"https://github.com/{self.repository}",
            "org.opencontainers.image.licenses": "MIT",
            "org.opencontainers.image.base.name": BASE_IMAGE,
        }
        ctr = (
            dag.container(platform=platform)
            .from_(BASE_IMAGE)
            .with_file("/usr/bin/hello", self.binary(platform), permissions=0o555)
            .with_user(NONROOT)
            .with_env_variable("PORT", str(PORT))
            .with_exposed_port(PORT)
            .with_entrypoint(["/usr/bin/hello"])
        )
        for key, value in labels.items():
            ctr = ctr.with_label(key, value)
        return ctr

    @function
    def image(self) -> dagger.File:
        """Every platform in one multi-arch OCI tarball."""
        return dag.container().as_tarball(
            platform_variants=[self.container(p) for p in PLATFORMS]
        )

    @function
    async def smoke_test(self) -> str:
        """Run the image for the engine's platform as a service and call it."""
        native = await dag.default_platform()
        app = self.container(native).as_service(use_entrypoint=True)
        return await (
            dag.container()
            .from_(CURL_IMAGE)
            .with_service_binding("app", app)
            .with_exec(
                ["curl", "-fsS", "--retry", "5", "--retry-connrefused", f"http://app:{PORT}/healthz"]
            )
            .with_exec(["curl", "-fsS", f"http://app:{PORT}/"])
            .stdout()
        )

    # --- Kubernetes bundles ------------------------------------------------

    def _helm(self, image_ref: str = "") -> dagger.Container:
        """Helm with the chart's default image set to `image_ref`.

        A digest in the reference wins; otherwise the chart's appVersion is
        the tag, and `helm package` sets that to `app_version`.
        """
        repository, _, digest = _split_ref(image_ref or self._tag_ref())
        return (
            dag.container()
            .from_(HELM_IMAGE)
            .with_env_variable("HELM_CACHE_HOME", "/tmp/helm/cache")
            .with_env_variable("HELM_CONFIG_HOME", "/tmp/helm/config")
            .with_env_variable("HELM_DATA_HOME", "/tmp/helm/data")
            .with_directory("/chart", self.source.directory(f"deploy/helm/{APP}"))
            .with_workdir("/chart")
            .with_exec(
                [
                    "sed", "-i", "-E",
                    "-e", rf"s|^  repository: .*$|  repository: {repository}|",
                    "-e", rf's|^  digest: .*$|  digest: "{digest}"|',
                    "values.yaml",
                ]
            )
        )

    @function
    async def helm_lint(self) -> str:
        """`helm lint --strict` the chart."""
        return await self._helm().with_exec(["helm", "lint", "--strict", "."]).stdout()

    @function
    def helm_template(
        self,
        image_ref: Annotated[str, Doc("Image to render: repo:tag or repo@sha256:...")] = "",
    ) -> dagger.File:
        """Render the chart with its default values."""
        _, tag, _ = _split_ref(image_ref or self._tag_ref())
        return (
            self._helm(image_ref)
            .with_exec(
                [
                    "helm", "template", APP, ".",
                    "--namespace", APP,
                    "--set", f"image.tag={tag or self.app_version}",
                ],
                redirect_stdout="/tmp/helm.yaml",
            )
            .file("/tmp/helm.yaml")
        )

    @function
    def helm_package(
        self,
        image_ref: Annotated[str, Doc("Image the chart defaults to")] = "",
    ) -> dagger.File:
        """Package the chart, versioned to match the image."""
        return (
            self._helm(image_ref)
            .with_exec(
                [
                    "helm", "package", ".",
                    "--version", self.app_version,
                    "--app-version", self.app_version,
                    "--destination", "/out",
                ]
            )
            .file(f"/out/{APP}-{self.app_version}.tgz")
        )

    @function
    def kustomize_build(
        self,
        overlay: Annotated[str, Doc("Overlay under deploy/kustomize/overlays")] = "prod",
        image_ref: Annotated[str, Doc("Image to render: repo:tag or repo@sha256:...")] = "",
    ) -> dagger.File:
        """Render one Kustomize overlay with the image we built."""
        ref = image_ref or self._tag_ref()
        _check_ref(ref)
        return (
            dag.container()
            .from_(KUSTOMIZE_IMAGE)
            .with_directory("/work", self.source.directory("deploy/kustomize"))
            .with_workdir(f"/work/overlays/{overlay}")
            .with_exec(["/app/kustomize", "edit", "set", "image", f"{APP}={ref}"])
            .with_exec(["/app/kustomize", "build", ".", "--output", "/tmp/out.yaml"])
            .file("/tmp/out.yaml")
        )

    @function
    def manifests(
        self,
        image_ref: Annotated[str, Doc("Image to render: repo:tag or repo@sha256:...")] = "",
    ) -> dagger.Directory:
        """Every rendered manifest: each Kustomize overlay plus the Helm chart."""
        out = dag.directory().with_file("helm.yaml", self.helm_template(image_ref))
        for overlay in OVERLAYS:
            out = out.with_file(
                f"kustomize-{overlay}.yaml", self.kustomize_build(overlay, image_ref)
            )
        return out

    # --- Security scans ----------------------------------------------------

    def _trivy(self) -> dagger.Container:
        # Dagger caches each step by its inputs; the date makes the
        # vulnerability database refresh at least once a day.
        return (
            dag.container()
            .from_(TRIVY_IMAGE)
            .with_env_variable("TRIVY_NO_PROGRESS", "true")
            .with_env_variable("TRIVY_CACHE_DIR", "/trivy")
            .with_env_variable("TRIVY_DB_DATE", datetime.date.today().isoformat())
            .with_exec(["trivy", "image", "--download-db-only"])
            .with_env_variable("TRIVY_SKIP_DB_UPDATE", "true")
            .with_directory("/reports", dag.directory())
        )

    async def _run_trivy(
        self, name: str, ctr: dagger.Container, args: list[str]
    ) -> tuple[ScanResult, dagger.Container]:
        report = f"/reports/{name}.json"
        ran = ctr.with_exec(
            ["trivy", *args, "--format", "json", "--output", report],
            expect=dagger.ReturnType.ANY,
        )
        if (code := await ran.exit_code()) != 0:
            raise RuntimeError(f"trivy {name} exited {code}:\n{await ran.stderr()}")
        raw = json.loads(await ran.file(report).contents())
        counts, blocking = _tally(raw, {s.strip().upper() for s in self.fail_on.split(",")})
        table = await ran.with_exec(["trivy", "convert", "--format", "table", report]).stdout()
        table = table.strip() or f"No findings for {name}."
        return ScanResult(name, counts, blocking, ran.file(report), table), ran

    async def _scan_image(self, platform: dagger.Platform) -> tuple[ScanResult, dagger.File]:
        arch = str(platform).split("/")[1]
        ctr = self._trivy().with_file("/scan/image.tar", self.container(platform).as_tarball())
        result, ran = await self._run_trivy(
            f"image-{arch}",
            ctr,
            ["image", "--input", "/scan/image.tar", "--scanners", "vuln,secret", "--list-all-pkgs"],
        )
        sbom = ran.with_exec(
            [
                "trivy", "convert", "--format", "cyclonedx",
                "--output", "/tmp/sbom.json", f"/reports/{result.name}.json",
            ]
        ).file("/tmp/sbom.json")
        return result, sbom

    async def _scan_all(
        self, manifests: dagger.Directory
    ) -> tuple[list[ScanResult], dict[str, dagger.File]]:
        """Scan both images, the rendered manifests and the source tree."""
        images, (config, _), (source, _) = await asyncio.gather(
            asyncio.gather(*(self._scan_image(p) for p in PLATFORMS)),
            self._run_trivy("manifests", self._trivy().with_directory("/scan", manifests), ["config", "/scan"]),
            self._run_trivy(
                "source",
                self._trivy().with_directory("/scan", self.source),
                ["fs", "--scanners", "vuln,secret", "/scan"],
            ),
        )
        results = [r for r, _ in images] + [config, source]
        # Keyed by architecture, e.g. "amd64", to match the published index.
        sboms = {r.name.removeprefix("image-"): sbom for r, sbom in images}
        return results, sboms

    @function
    async def scan(self) -> str:
        """Run every Trivy scan and print the findings; fail if the gate trips."""
        results, _ = await self._scan_all(self.manifests())
        _enforce(results, self.fail_on)
        return "\n".join(f"== {r.name}\n{r.table}" for r in results)

    # --- Publish and sign ----------------------------------------------------

    async def _publish(self) -> tuple[str, str]:
        """Push the multi-arch image, then the chart pointing at its digest.

        Returns (image `repo@sha256:...`, chart `repo/name@sha256:...`).
        """
        published = await _push_within_timeout(
            "the image",
            self.image_repo,
            dag.container().publish(
                self._tag_ref(), platform_variants=[self.container(p) for p in PLATFORMS]
            ),
        )
        repository, _, digest = _split_ref(published)
        image_ref = f"{repository}@{digest}"

        target = f"{self.image_repo}/charts"
        out = await _push_within_timeout(
            "the Helm chart",
            target,
            self._helm(image_ref)
            .with_file("/tmp/chart.tgz", self.helm_package(image_ref))
            .with_exec(["sh", "-c", f"helm push /tmp/chart.tgz oci://{target} 2>&1"])
            .stdout(),
        )
        found = re.search(r"Digest:\s*(sha256:[a-f0-9]{64})", out)
        if not found:
            raise RuntimeError(f"helm push did not report a digest:\n{out}")
        return image_ref, f"{target}/{APP}@{found.group(1)}"

    def _signer(
        self,
        oidc_request_url: dagger.Secret | None,
        oidc_request_token: dagger.Secret | None,
        cosign_key: dagger.Secret | None,
        cosign_password: dagger.Secret | None,
    ) -> "Signer | None":
        """Pick how to sign from the secrets we were given, if any."""
        cosign = dag.container().from_(COSIGN_IMAGE)
        if cosign_key is not None:
            if cosign_password is None:
                raise ValueError("--cosign-key needs --cosign-password")
            key = "/run/secrets/cosign.key"
            ctr = (
                cosign.with_mounted_secret(key, cosign_key, owner=NONROOT, mode=0o400)
                .with_secret_variable("COSIGN_PASSWORD", cosign_password)
                # An empty signing config: no transparency log, no timestamp
                # authority, so nothing leaves the registry you push to.
                .with_exec(["cosign", "signing-config", "create", "--out", "/tmp/offline.json"])
                .with_exec(["cosign", "public-key", "--key", key, "--outfile", "/tmp/cosign.pub"])
            )
            return Signer(
                ctr=ctr,
                mode="cosign key pair, offline (no transparency log)",
                sign_args=["--key", key, "--signing-config", "/tmp/offline.json"],
                verify_args=["--key", "cosign.pub", "--insecure-ignore-tlog=true"],
                public_key=ctr.file("/tmp/cosign.pub"),
            )
        if oidc_request_url is not None and oidc_request_token is not None:
            if not re.fullmatch(r"[\w.\-]+/[\w.\-]+", self.repository):
                raise ValueError(f"not a GitHub owner/repo: {self.repository!r}")
            # Only this repo's workflow, on any branch or tag, may have signed.
            identity = (
                rf"^https://github\.com/{re.escape(self.repository)}/"
                rf"{re.escape(SIGNING_WORKFLOW)}@refs/"
            )
            # cosign finds these two variables and fetches a fresh GitHub
            # OIDC token itself, so the token can't expire mid-pipeline.
            ctr = cosign.with_secret_variable(
                "ACTIONS_ID_TOKEN_REQUEST_URL", oidc_request_url
            ).with_secret_variable("ACTIONS_ID_TOKEN_REQUEST_TOKEN", oidc_request_token)
            return Signer(
                ctr=ctr,
                mode="keyless: a Sigstore certificate for this repo's workflow, logged in Rekor",
                sign_args=[],
                verify_args=[
                    "--certificate-identity-regexp", identity,
                    "--certificate-oidc-issuer", GITHUB_OIDC_ISSUER,
                ],
            )
        return None

    async def _platform_digests(self, image_ref: str) -> dict[str, str]:
        """Map each architecture in a published index to its manifest digest."""
        manifest = await (
            dag.container().from_(CRANE_IMAGE).with_exec(["crane", "manifest", image_ref]).stdout()
        )
        return {
            m["platform"]["architecture"]: m["digest"]
            for m in json.loads(manifest)["manifests"]
            if m.get("platform", {}).get("os") == "linux"
        }

    async def _sign(
        self, signer: "Signer", image_ref: str, chart_ref: str, sboms: dict[str, dagger.File]
    ) -> list[tuple[str, str]]:
        """Sign the image and chart, attest each platform's SBOM, then verify
        all of it the way a consumer would. Returns what each verify command
        checks, with the command."""
        repository, _, _ = _split_ref(image_ref)
        platforms = await self._platform_digests(image_ref)
        if set(platforms) != set(sboms):
            raise RuntimeError(f"index platforms {sorted(platforms)} != SBOMs {sorted(sboms)}")

        ctr = signer.ctr
        for arch, sbom in sboms.items():
            ctr = ctr.with_file(f"/sbom/{arch}.cdx.json", sbom)
        # --recursive signs the index and every platform manifest in it.
        ctr = ctr.with_exec(["cosign", "sign", "--yes", "--recursive", *signer.sign_args, image_ref])
        for arch, digest in platforms.items():
            ctr = ctr.with_exec(
                [
                    "cosign", "attest", "--yes", "--type", "cyclonedx",
                    "--predicate", f"/sbom/{arch}.cdx.json",
                    *signer.sign_args, f"{repository}@{digest}",
                ]
            )
        ctr = ctr.with_exec(["cosign", "sign", "--yes", *signer.sign_args, chart_ref])

        # Verify with exactly the commands we hand to consumers.
        verify = [("image index", ["cosign", "verify", *signer.verify_args, image_ref])]
        verify += [
            (
                f"linux/{arch} SBOM attestation",
                ["cosign", "verify-attestation", "--type", "cyclonedx", *signer.verify_args, f"{repository}@{d}"],
            )
            for arch, d in platforms.items()
        ]
        verify += [("Helm chart", ["cosign", "verify", *signer.verify_args, chart_ref])]
        if signer.public_key is not None:
            ctr = ctr.with_file("cosign.pub", signer.public_key)
        for _, cmd in verify:
            ctr = ctr.with_exec(cmd)
        await _push_within_timeout("the signatures and attestations", repository, ctr.sync())
        return [(what, shlex.join(cmd)) for what, cmd in verify]

    # --- Everything ----------------------------------------------------------

    @function
    async def ci(
        self,
        publish: Annotated[bool, Doc("Push the image and chart once every check passes")] = False,
        oidc_request_url: Annotated[
            dagger.Secret | None,
            Doc("Keyless signing in GitHub Actions: env://ACTIONS_ID_TOKEN_REQUEST_URL"),
        ] = None,
        oidc_request_token: Annotated[
            dagger.Secret | None,
            Doc("Keyless signing in GitHub Actions: env://ACTIONS_ID_TOKEN_REQUEST_TOKEN"),
        ] = None,
        cosign_key: Annotated[
            dagger.Secret | None, Doc("Sign with a cosign private key instead, e.g. file://cosign.key")
        ] = None,
        cosign_password: Annotated[
            dagger.Secret | None, Doc("Password for --cosign-key, e.g. env://COSIGN_PASSWORD")
        ] = None,
    ) -> dagger.Directory:
        """Test, build, bundle and scan; optionally publish and sign.

        Returns a `dist` directory holding the multi-arch image tarball, the
        packaged chart, rendered manifests, SBOMs, scan reports and a
        Markdown summary.

        With --publish, the image and chart are signed and each platform's
        SBOM is attested when signing secrets are given: keyless through
        GitHub's OIDC token in CI, or with a cosign key pair anywhere else.
        """
        _check_ref(self._tag_ref())
        signer = self._signer(oidc_request_url, oidc_request_token, cosign_key, cosign_password)
        # Independent checks run in parallel; the first failure stops the run.
        await asyncio.gather(self.test(), self.helm_lint(), self.smoke_test())
        results, sboms = await self._scan_all(self.manifests())
        _enforce(results, self.fail_on)

        image_ref, chart_ref, verify = self._tag_ref(), "", []
        if publish:
            # Bundles that point at a published image use its digest.
            image_ref, chart_ref = await self._publish()
            if signer is not None:
                verify = await self._sign(signer, image_ref, chart_ref, sboms)

        sizes = dict(
            zip(
                PLATFORMS,
                await asyncio.gather(*(self.container(p).as_tarball().size() for p in PLATFORMS)),
            )
        )

        dist = (
            dag.directory()
            .with_file(f"image/{APP}-{self.app_version}.oci.tar", self.image())
            .with_file(f"helm/{APP}-{self.app_version}.tgz", self.helm_package(image_ref))
            .with_directory("manifests", self.manifests(image_ref))
        )
        for arch, sbom in sboms.items():
            dist = dist.with_file(f"sbom/{APP}-{arch}.cdx.json", sbom)
        for r in results:
            dist = dist.with_file(f"reports/{r.name}.json", r.report).with_new_file(
                f"reports/{r.name}.txt", r.table + "\n"
            )
        published = None
        if publish:
            exported = signer is not None and signer.public_key is not None
            if exported:
                dist = dist.with_file("signing/cosign.pub", signer.public_key, permissions=0o644)
            published = Published(
                image_ref, chart_ref, signer.mode if signer else "", verify, exported
            )
        return dist.with_new_file("summary.md", _summary(self, results, sizes, published))

    def _tag_ref(self) -> str:
        return f"{self.image_repo}:{self.app_version}"


# --- Helpers -------------------------------------------------------------------


async def _push_within_timeout[T](what: str, where: str, pending: Awaitable[T]) -> T:
    """Await a push, but give up after PUSH_TIMEOUT_MINUTES."""
    try:
        return await asyncio.wait_for(pending, PUSH_TIMEOUT_MINUTES * 60)
    except TimeoutError:
        registry = where.split("/")[0]
        raise RuntimeError(
            f"pushing {what} to {where} did not finish within {PUSH_TIMEOUT_MINUTES} minutes; "
            f"the registry {registry} may be down or stalling uploads"
        ) from None


def _check_ref(ref: str) -> None:
    if not REF_PATTERN.match(ref):
        raise ValueError(f"not an image reference this pipeline accepts: {ref!r}")


def _split_ref(ref: str) -> tuple[str, str, str]:
    """`host/repo:tag@sha256:x` -> (`host/repo`, `tag`, `sha256:x`)."""
    _check_ref(ref)
    name, _, digest = ref.partition("@")
    head, _, last = name.rpartition("/")
    last, _, tag = last.partition(":")
    return f"{head}/{last}", tag, digest


def _tally(raw: dict, fail_on: set[str]) -> tuple[dict[str, int], list[str]]:
    """Count findings by severity and list the ones that break the gate.

    A vulnerability only blocks once a fix exists; secrets and failed
    misconfiguration checks always do.
    """
    counts = dict.fromkeys(SEVERITIES, 0)
    blocking: list[str] = []
    for result in raw.get("Results") or []:
        target = result.get("Target", "?")
        findings = [
            (v["Severity"], f"{v['VulnerabilityID']} in {v.get('PkgName', '?')}", bool(v.get("FixedVersion")))
            for v in result.get("Vulnerabilities") or []
        ]
        findings += [
            (s["Severity"], f"secret {s.get('RuleID', '?')}", True)
            for s in result.get("Secrets") or []
        ]
        findings += [
            (m["Severity"], f"{m.get('ID', '?')}: {m.get('Title', '')}", True)
            for m in result.get("Misconfigurations") or []
            if m.get("Status") == "FAIL"
        ]
        for severity, what, actionable in findings:
            counts[severity] = counts.get(severity, 0) + 1
            if actionable and severity in fail_on:
                blocking.append(f"{severity} {what} ({target})")
    return counts, blocking


def _enforce(results: list[ScanResult], fail_on: str) -> None:
    blocking = [f"{r.name}: {b}" for r in results for b in r.blocking]
    if blocking:
        details = "\n".join(f"  - {b}" for b in blocking)
        tables = "\n".join(f"== {r.name}\n{r.table}" for r in results if not r.passed)
        raise RuntimeError(f"security gate ({fail_on}) failed:\n{details}\n\n{tables}")


def _summary(
    ci: DaggerCi,
    results: list[ScanResult],
    sizes: dict[dagger.Platform, int],
    published: Published | None,
) -> str:
    lines = [
        f"## dagger-ci `{ci.app_version}`",
        "",
        f"Base image: `{BASE_IMAGE.split('@')[0]}`, pinned by digest.",
        "",
        "| Platform | Image tarball |",
        "| --- | ---: |",
        *(f"| `{p}` | {size / 1024 / 1024:.1f} MiB |" for p, size in sizes.items()),
        "",
        f"### Trivy (the gate fails on {ci.fail_on})",
        "",
        "| Scan | " + " | ".join(s.title() for s in SEVERITIES) + " | Gate |",
        "| --- | " + " | ".join("---:" for _ in SEVERITIES) + " | --- |",
        *(
            f"| {r.name} | "
            + " | ".join(str(r.counts.get(s, 0)) for s in SEVERITIES)
            + f" | {'pass' if r.passed else 'FAIL'} |"
            for r in results
        ),
        "",
    ]
    if published is None:
        lines += ["Nothing was published: this run only built, bundled and scanned.", ""]
        return "\n".join(lines)

    expiry = (
        " (ttl.sh deletes tags without a time in them after about an hour)"
        if published.image_ref.startswith("ttl.sh/")
        else ""
    )
    lines += [
        f"### Published{expiry}",
        "",
        f"- Image: `{published.image_ref}`",
        f"- Chart: `oci://{published.chart_ref}` (version `{ci.app_version}`)",
        "",
    ]
    if published.signed_with:
        key_note = (
            " `cosign.pub` is in `signing/` next to this summary."
            if published.public_key_exported
            else ""
        )
        lines += [
            f"Signed with {published.signed_with}. The pipeline already ran these checks;",
            f"run them yourself with cosign v3 to check what you pull.{key_note}",
            "",
            "```sh",
            *(f"# {what}\n{cmd}" for what, cmd in published.verify_commands),
            "```",
            "",
        ]
    else:
        lines += ["**Not signed:** no signing secrets were given.", ""]
    return "\n".join(lines)
