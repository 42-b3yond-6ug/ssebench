FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# The runtime of the agent container in sidecar mode: the entrypoint, the MCP
# server and the evaluator. It holds no task files; the project's source tree
# and the daemon's sockets are shared from the task container at run time.

# The evaluator and the MCP server are members of the uv workspace at the
# repository root. Each venv is synced from a copy of just the workspace files
# it needs, directly at its final location; --no-editable installs the SDK into
# the venv, so /src is not needed at run time.
FROM ubuntu:26.04 AS python-builder
COPY --from=uv /uv /bin/
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY sdk/python/pyproject.toml sdk/python/README.md sdk/python/
COPY sdk/python/sse/ sdk/python/sse/
COPY runtime/evaluator/pyproject.toml runtime/evaluator/
COPY runtime/mcp/pyproject.toml runtime/mcp/
RUN UV_PROJECT_ENVIRONMENT=/evaluator/.venv \
        uv sync --package ssebench-evaluator --frozen --no-dev --no-editable && \
    UV_PROJECT_ENVIRONMENT=/mcp/.venv \
        uv sync --package ssebench-mcp --frozen --no-dev --no-editable
COPY runtime/evaluator/pyproject.toml runtime/evaluator/*.py /evaluator/
# The judge's code, prompts and rubric only: /evaluator is readable by the agent,
# so the calibration set, which holds reference findings, stays out.
COPY runtime/evaluator/judge/*.py runtime/evaluator/judge/*.md runtime/evaluator/judge/*.yaml /evaluator/judge/
COPY runtime/mcp/pyproject.toml runtime/mcp/*.py /mcp/

# The venvs need neither the shared libpython, since the python binary is static,
# nor Tk, the C headers and pip, and many tool images store their own copy of this
# directory. The last command fails the build if the binary stops being static.
RUN cd /root/.local/share/uv/python && \
    for python in cpython-*/; do \
        rm -rf "${python}"include "${python}"share \
            "${python}"lib/libpython* "${python}"lib/libtcl* "${python}"lib/tcl* \
            "${python}"lib/libtk* "${python}"lib/tk* "${python}"lib/itcl* "${python}"lib/thread* \
            "${python}"lib/python3.*/ensurepip "${python}"lib/python3.*/idlelib \
            "${python}"lib/python3.*/tkinter "${python}"lib/python3.*/site-packages/pip* ; \
    done && \
    /evaluator/.venv/bin/python -c "import ssl"


# Cross-compiled on the build platform, as in images/runtime, so building for
# another architecture needs no emulation here.
FROM --platform=$BUILDPLATFORM golang:1.27-bookworm AS entrypoint-builder
COPY runtime/entrypoint/ /build/
WORKDIR /build
ARG TARGETOS TARGETARCH VERSION=dev
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -ldflags="-s -w -X main.version=${VERSION}" -o /entrypoint ./cmd/ssebench-entrypoint


# The entrypoint, laid out like the runtime image (images/runtime). Passing
#   --build-context runtime=docker-image://<registry>/runtime:<version>
# replaces this stage, and skips the build above.
FROM scratch AS runtime
COPY --from=entrypoint-builder /entrypoint /usr/local/bin/entrypoint


FROM ubuntu:26.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  ca-certificates \
  curl \
  git \
  wget && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

# Agents run as the non-root user "model" (uid/gid 1000), which owns the shared
# source tree. The ubuntu image already has a user "ubuntu" with uid/gid 1000.
RUN userdel --remove ubuntu && \
    groupadd -g 1000 model && \
    useradd -m -u 1000 -g 1000 -s /bin/bash model && \
    su model -c "git config --global user.name 'SSEBench Agent' && git config --global user.email 'agent@ssebench.invalid'"

COPY --from=uv /uv /uvx /bin/
COPY --from=python-builder /root/.local/share/uv/python /root/.local/share/uv/python
COPY --from=python-builder /evaluator /evaluator
COPY --from=python-builder /mcp /mcp

COPY --from=runtime /usr/local/bin/entrypoint /usr/local/bin/entrypoint
# Whether the entrypoint gives the agent its settings (--agent-setting); the CLI
# refuses settings for an image without the label, whose entrypoint would ignore
# them. A runtime image without the label passes AGENT_SETTINGS=0.
ARG AGENT_SETTINGS=1
LABEL ssebench.agent-settings="${AGENT_SETTINGS}"
ENTRYPOINT [ "/usr/local/bin/entrypoint", "--mode", "sidecar", "--" ]
