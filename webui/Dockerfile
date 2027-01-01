# The web UI: the client, the API server, the terminal helper (pty-proxy), the
# ssebench CLI with its Kubernetes client, and the docker and kubectl CLIs. Build from the repository root:
#
#   docker buildx build -f webui/Dockerfile --build-arg VERSION="$(cat VERSION)" -t ssebench-webui .
#
# The server finds and reaches runs through `ssebench runs`, which uses the
# Docker backend unless SSEBENCH_BACKEND says otherwise. That backend manages the
# run containers of the Docker daemon it talks to, so it needs that daemon's
# socket, and it reaches the SSEBench daemon in each run container by the
# container's IP address. Run it on the host network with the socket mounted:
#
#   docker run --rm --network host -v /var/run/docker.sock:/var/run/docker.sock ssebench-webui
#
# On Kubernetes, SSEBENCH_BACKEND=kubernetes needs neither the socket nor the
# host network; see deploy/helm/ssebench.
#
# Most build steps run on the build platform, so a multi-platform build needs
# little emulation; the CLI is pure Python and installs on the target platform.

FROM --platform=$BUILDPLATFORM oven/bun:1.5.0 AS web
WORKDIR /src
COPY package.json bun.lock bunfig.toml ./
COPY webui/package.json webui/
COPY docs/package.json docs/
RUN bun install --frozen-lockfile --filter ssebench-webui
COPY webui/ webui/
RUN bun run --cwd webui build && \
    bun build webui/server/index.ts --target=bun --outfile=/out/server/index.js


FROM --platform=$BUILDPLATFORM golang:1.27-alpine AS pty-proxy
WORKDIR /build
COPY webui/pty-proxy/go.mod webui/pty-proxy/go.sum ./
RUN go mod download
COPY webui/pty-proxy/ ./
ARG TARGETOS TARGETARCH VERSION=dev
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -ldflags="-s -w -X main.version=${VERSION}" -o /pty-proxy .


FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv


# The uv of the build platform: the target's uv would run under emulation and
# fetch a Python for the target, which the build stage cannot run.
FROM --platform=$BUILDPLATFORM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS build-uv


FROM --platform=$BUILDPLATFORM oven/bun:1.5.0-slim AS cli-wheel
# The wheel of the CLI carries the assets it needs (see bench/hatch_build.py).
COPY --from=build-uv /uv /usr/local/bin/uv
WORKDIR /repo
COPY . .
RUN uv build --package ssebench --wheel --out-dir /wheel && \
    uv build --package ssebench-sdk --wheel --out-dir /wheel


FROM docker:29.10.2-cli AS docker-cli


FROM registry.k8s.io/kubectl:v1.38.0@sha256:7e9c684fa950b451d3e0a1a70f58ed5896873280819abdf83987bddbac65e9c5 AS kubectl


FROM oven/bun:1.5.0-slim
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
# `ssebench runs endpoint` and `runs exec` run kubectl on the Kubernetes backend.
COPY --from=kubectl /bin/kubectl /usr/local/bin/kubectl
# The ssebench CLI, in an environment of its own with its own Python, at
# /usr/local/bin/ssebench. The kubernetes extra is the Python client of the
# Kubernetes backend. The SDK comes from this commit too: PyPI has only released
# SDKs, and a tag's images build before its SDK is published there.
COPY --from=cli-wheel /wheel/ /tmp/wheel/
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv \
    UV_TOOL_DIR=/opt/ssebench/tool UV_TOOL_BIN_DIR=/usr/local/bin \
    UV_PYTHON_INSTALL_DIR=/opt/ssebench/python \
    uv tool install --python 3.12 \
      --with "ssebench-sdk @ file://$(ls /tmp/wheel/ssebench_sdk-*.whl)" \
      "ssebench[kubernetes] @ file://$(ls /tmp/wheel/ssebench-*.whl)" && \
    rm -rf /tmp/wheel /root/.cache/uv
# The server serves ./dist and runs ../pty-proxy/pty-proxy relative to its own
# directory.
WORKDIR /app
COPY --from=web /src/webui/dist/ dist/
COPY --from=web /out/server/ server/
COPY --from=pty-proxy /pty-proxy pty-proxy/pty-proxy
# The launch wizard lists the models and agents by reading these directories.
COPY models/ models/
COPY agents/ agents/
# Runs as root: whoever can use the Docker socket is root on its host anyway,
# and the socket's group differs between hosts.
# The CLI runs in /app, so its results/ is /app/results.
ENV PORT=3001 \
    SSEBENCH_CLI=ssebench \
    SSEBENCH_PATH=/app
EXPOSE 3001
CMD ["bun", "server/index.js"]
