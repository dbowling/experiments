# syntax=docker/dockerfile:1
#
# A uv-managed Python CLI on the official Python image.
#
# Multi-arch: CI builds this once per platform. On a single amd64 runner,
# every RUN step for linux/arm64 runs under QEMU emulation. Nothing here
# compiles code, so emulation costs seconds. See ../README.md for when to
# switch to native arm64 runners.
#
# The builder and runtime stages MUST use the same Python image: the
# virtual environment records the interpreter's path and version. Both lines
# carry the same tag and digest, so Dependabot updates them together.

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# --- build: resolve and install into /app/.venv ------------------------------
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src

# Dependencies first, so a code change doesn't reinstall them.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-dev --no-install-project

COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable

# --- runtime ----------------------------------------------------------------
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e

# The app runs from its own virtual environment and never needs pip. pip's
# vendored copies of other packages (setuptools, urllib3, ...) are reported
# as vulnerabilities, so removing it keeps the scan clean. See ../LESSONS.md.
RUN python -m pip uninstall --yes --no-cache-dir --root-user-action=ignore pip \
 && rm -rf /usr/local/lib/python3.*/ensurepip

COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Numeric, so Kubernetes can enforce runAsNonRoot without a passwd entry.
USER 65532:65532
ENTRYPOINT ["hello"]
