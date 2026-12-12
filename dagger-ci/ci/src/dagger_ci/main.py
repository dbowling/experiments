import asyncio
import dataclasses
import datetime
import json
import re
from typing import Annotated

import dagger
from dagger import DefaultPath, Doc, Ignore, dag, function, object_type

# --- Pinned toolchain ------------------------------------------------------
# Chainguard's free tier only publishes `latest`, so those images are pinned
# by digest. To bump one: docker buildx imagetools inspect <image>:<tag>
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
# Trivy 0.69.4-0.69.6 were compromised in March 2026; this is a later release,
# pinned by digest.
TRIVY_IMAGE = (
    "aquasec/trivy:0.77.0"
    "@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36"
)

APP = "dagger-ci-hello"
PLATFORMS = [dagger.Platform("linux/amd64"), dagger.Platform("linux/arm64")]
OVERLAYS = ["dev", "prod"]
NONROOT = "65532:65532"
PORT = 8080
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"]
REF_PATTERN = re.compile(r"^[a-z0-9.\-]+(:[0-9]+)?(/[a-z0-9._\-]+)+(:[\w.\-]+)?(@sha256:[a-f0-9]{64})?$")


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
    image_repo: Annotated[
        str, Doc("Repository to publish to; ttl.sh deletes images after 24h")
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
            "org.opencontainers.image.source": "https://github.com/dbowling/experiments",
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
        sboms = {f"{APP}-{r.name.removeprefix('image-')}.cdx.json": sbom for r, sbom in images}
        return results, sboms

    @function
    async def scan(self) -> str:
        """Run every Trivy scan and print the findings; fail if the gate trips."""
        results, _ = await self._scan_all(self.manifests())
        _enforce(results, self.fail_on)
        return "\n".join(f"== {r.name}\n{r.table}" for r in results)

    # --- Publish -----------------------------------------------------------

    @function
    async def publish(self) -> str:
        """Push the multi-arch image and Helm chart without checking anything
        first. Prefer `ci --publish`, which publishes only once all checks pass."""
        image_ref, chart_ref = await self._publish()
        return f"image: {image_ref}\nchart: {chart_ref}\n"

    async def _publish(self) -> tuple[str, str]:
        """Returns (image repo@digest, chart reference)."""
        published = await dag.container().publish(
            self._tag_ref(), platform_variants=[self.container(p) for p in PLATFORMS]
        )
        repository, _, digest = _split_ref(published)
        image_ref = f"{repository}@{digest}"

        target = f"oci://{self.image_repo}/charts"
        out = await (
            self._helm(image_ref)
            .with_file("/tmp/chart.tgz", self.helm_package(image_ref))
            .with_exec(["sh", "-c", f"helm push /tmp/chart.tgz {target} 2>&1"])
            .stdout()
        )
        chart_ref = f"{target}/{APP}:{self.app_version}"
        if found := re.search(r"Digest:\s*(sha256:[a-f0-9]{64})", out):
            chart_ref += f"@{found.group(1)}"
        return image_ref, chart_ref

    # --- Everything ----------------------------------------------------------

    @function
    async def ci(
        self,
        publish: Annotated[bool, Doc("Push the image and chart once every check passes")] = False,
    ) -> dagger.Directory:
        """Test, build, bundle and scan; optionally publish.

        Returns a `dist` directory holding the multi-arch image tarball, the
        packaged chart, rendered manifests, SBOMs, scan reports and a
        Markdown summary.
        """
        _check_ref(self._tag_ref())
        # Independent checks run in parallel; the first failure stops the run.
        await asyncio.gather(self.test(), self.helm_lint(), self.smoke_test())
        results, sboms = await self._scan_all(self.manifests())
        _enforce(results, self.fail_on)

        image_ref, chart_ref = self._tag_ref(), ""
        if publish:
            # Bundles that point at a published image use its digest.
            image_ref, chart_ref = await self._publish()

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
        for name, sbom in sboms.items():
            dist = dist.with_file(f"sbom/{name}", sbom)
        for r in results:
            dist = dist.with_file(f"reports/{r.name}.json", r.report).with_new_file(
                f"reports/{r.name}.txt", r.table + "\n"
            )
        summary = _summary(self, results, sizes, image_ref if publish else "", chart_ref)
        return dist.with_new_file("summary.md", summary)

    def _tag_ref(self) -> str:
        return f"{self.image_repo}:{self.app_version}"


# --- Helpers -------------------------------------------------------------------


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
    image_ref: str,
    chart_ref: str,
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
    if image_ref:
        expiry = " (ttl.sh deletes both after 24 hours)" if image_ref.startswith("ttl.sh/") else ""
        lines += [
            f"### Published{expiry}",
            "",
            f"- Image: `{image_ref}`",
            f"- Chart: `{chart_ref}`",
            "",
        ]
    else:
        lines += ["Nothing was published: this run only built, bundled and scanned.", ""]
    return "\n".join(lines)
