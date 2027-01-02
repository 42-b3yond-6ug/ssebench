ARG OPENCODE_VERSION=1.19.6

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# The evaluator and the MCP server are members of the uv workspace at the
# repository root. Each venv is synced from a copy of just the workspace files
# it needs, directly at its final location; --no-editable installs the SDK into
# the venv, so /src is not needed at run time.
FROM ubuntu:24.04 AS python-builder
COPY --from=uv /uv /bin/
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY sdk/python/pyproject.toml sdk/python/README.md sdk/python/
COPY sdk/python/sse/ sdk/python/sse/
COPY runtime/evaluator/pyproject.toml runtime/evaluator/
COPY runtime/mcp/pyproject.toml runtime/mcp/
RUN UV_PROJECT_ENVIRONMENT=/evaluator/.venv \
        uv sync --package ssebench-evaluator --frozen --no-dev --no-editable && \
    UV_PROJECT_ENVIRONMENT=/ssebench/mcp/.venv \
        uv sync --package ssebench-mcp --frozen --no-dev --no-editable
COPY runtime/evaluator/pyproject.toml runtime/evaluator/*.py /evaluator/
# The judge's code, prompts and rubric only: /evaluator is readable by the agent,
# so the calibration set, which holds reference findings, stays out.
COPY runtime/evaluator/judge/*.py runtime/evaluator/judge/*.md runtime/evaluator/judge/*.yaml /evaluator/judge/
COPY runtime/mcp/pyproject.toml runtime/mcp/*.py /ssebench/mcp/

# Plugins: plugins.yaml and the schema always ship, so the entrypoint validates
# them at startup; a venv per plugin is installed only for the plugins this run
# selected (PLUGINS is a space-separated list). A plugin with a pyproject.toml
# gets its own venv next to its code, like the evaluator, and run.sh runs it
# with that venv's Python; a plugin without one is only its files.
ARG PLUGINS=""
COPY runtime/plugins/ /src/runtime/plugins/
RUN mkdir -p /plugins && \
    cp /src/runtime/plugins/plugins.yaml /src/runtime/plugins/schema.json /plugins/ && \
    for name in ${PLUGINS}; do \
        cp -r "/src/runtime/plugins/${name}/." "/plugins/${name}/" && \
        if [ -f "/plugins/${name}/pyproject.toml" ]; then \
            UV_PROJECT_ENVIRONMENT="/plugins/${name}/.venv" \
                uv sync --package "ssebench-plugin-${name}" --frozen --no-dev --no-editable ; \
        fi && \
        chmod +x "/plugins/${name}/run.sh" || exit 1 ; \
    done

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


# Only unpacks downloads, so it runs on the build platform; TARGETARCH picks the
# builds to fetch. To bump OPENCODE_VERSION, update both checksums from the
# release's assets, and the plugin SDK in images/sandbox/opencode/.
#
# OpenCode's grep, glob and list tools run ripgrep: one on the PATH, or else one
# it downloads, which a run container cannot. The static musl builds run on any
# case image.
FROM --platform=$BUILDPLATFORM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS opencode-downloader
RUN apk add --no-cache wget ca-certificates
ARG TARGETARCH
ARG OPENCODE_VERSION
ARG OPENCODE_SHA256_AMD64=47734e08968b30cc22a0bffb6d9feeed76ad4aa743213a12122040392d09a057
ARG OPENCODE_SHA256_ARM64=5b68c1f4c5e75b4134e664cc8f36d634d64208d4fcfe5bcf3b48bab699c2dbac
ARG RIPGREP_VERSION=15.2.0
ARG RIPGREP_SHA256_AMD64=33e15bcf1624b25cdd2a55813a47a2f95dbe126268203e76aa6a585d1e7b149c
ARG RIPGREP_SHA256_ARM64=800b1e7206afe799dfb5a6901f23147cfaabe0e52210538100f61e86e1740915
RUN case "${TARGETARCH}" in \
      amd64) asset=x64; sha256="${OPENCODE_SHA256_AMD64}" ;; \
      arm64) asset=arm64; sha256="${OPENCODE_SHA256_ARM64}" ;; \
      *) echo "no opencode release for ${TARGETARCH}" >&2; exit 1 ;; \
    esac && \
    wget -qO /tmp/opencode.tar.gz \
        "https://github.com/anomalyco/opencode/releases/download/v${OPENCODE_VERSION}/opencode-linux-${asset}.tar.gz" && \
    echo "${sha256}  /tmp/opencode.tar.gz" | sha256sum -c - && \
    tar -xzf /tmp/opencode.tar.gz -C /usr/local/bin/ && \
    chmod +x /usr/local/bin/opencode && \
    rm /tmp/opencode.tar.gz
RUN case "${TARGETARCH}" in \
      amd64) target=x86_64-unknown-linux-musl; sha256="${RIPGREP_SHA256_AMD64}" ;; \
      arm64) target=aarch64-unknown-linux-musl; sha256="${RIPGREP_SHA256_ARM64}" ;; \
      *) echo "no ripgrep release for ${TARGETARCH}" >&2; exit 1 ;; \
    esac && \
    name="ripgrep-${RIPGREP_VERSION}-${target}" && \
    wget -qO /tmp/ripgrep.tar.gz \
        "https://github.com/BurntSushi/ripgrep/releases/download/${RIPGREP_VERSION}/${name}.tar.gz" && \
    echo "${sha256}  /tmp/ripgrep.tar.gz" | sha256sum -c - && \
    tar -xzf /tmp/ripgrep.tar.gz -C /tmp && \
    install -m 0755 "/tmp/${name}/rg" /usr/local/bin/rg && \
    rm -r /tmp/ripgrep.tar.gz "/tmp/${name}"


# OpenCode's plugin SDK, which an OpenCode server otherwise installs from npm
# into ~/.config/opencode on its first request; a run container cannot reach
# npm. The lockfile pins every transitive dependency: to bump it, set the
# version in package.json to OPENCODE_VERSION and run
# `npm install --package-lock-only --ignore-scripts` in that directory.
FROM node:26.15.1-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS opencode-config
ARG OPENCODE_VERSION
WORKDIR /home/model/.config/opencode
COPY images/sandbox/opencode/package.json images/sandbox/opencode/package-lock.json ./
# Nothing reads source maps and type declarations at run time, and every task's
# tool image stores its own copy of this directory.
RUN pinned="$(node -p 'require("./package.json").dependencies["@opencode-ai/plugin"]')" && \
    if [ "${pinned}" != "${OPENCODE_VERSION}" ]; then \
      echo "images/sandbox/opencode pins plugin SDK ${pinned}, not OpenCode ${OPENCODE_VERSION}" >&2; exit 1; \
    fi && \
    npm ci --ignore-scripts --omit=dev --no-audit --no-fund --cache /tmp/npm-cache && \
    find node_modules -type f \( -name '*.map' -o -name '*.d.ts' -o -name '*.d.mts' -o -name '*.d.cts' \) -delete && \
    rm -r /tmp/npm-cache


# Both binaries are cross-compiled on the build platform, as in images/runtime,
# so building for another architecture needs no emulation here.
FROM --platform=$BUILDPLATFORM rust:1.98.1-alpine AS daemon-builder
# zig is the C compiler and linker for the musl targets.
RUN apk add --no-cache cargo-zigbuild musl-dev
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) echo x86_64-unknown-linux-musl ;; \
      arm64) echo aarch64-unknown-linux-musl ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac > /rust-target && \
    rustup target add "$(cat /rust-target)"
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY sdk/daemon/Cargo.toml sdk/daemon/
# The dependencies in a layer of their own, built for an empty daemon, so a
# change to the daemon's source compiles the daemon alone.
RUN mkdir sdk/daemon/src && \
    touch sdk/daemon/src/lib.rs && \
    echo 'fn main() {}' > sdk/daemon/src/main.rs && \
    cargo zigbuild --release --locked --bin ssebench-daemon --target "$(cat /rust-target)" && \
    cargo clean --release --locked --package ssebench --target "$(cat /rust-target)" && \
    rm -r sdk/daemon/src
COPY sdk/daemon/src/ sdk/daemon/src/
RUN target="$(cat /rust-target)" && \
    cargo zigbuild --release --locked --bin ssebench-daemon --target "$target" && \
    cp "target/$target/release/ssebench-daemon" /ssebench-daemon


FROM --platform=$BUILDPLATFORM golang:1.27-bookworm AS entrypoint-builder
COPY runtime/entrypoint/ /build/
WORKDIR /build
ARG TARGETOS TARGETARCH VERSION=dev
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH go build -ldflags="-s -w -X main.version=${VERSION}" -o /entrypoint ./cmd/ssebench-entrypoint


# The daemon and the entrypoint, laid out like the runtime image
# (images/runtime). Passing
#   --build-context runtime=docker-image://<registry>/runtime:<version>
# replaces this stage, and skips both builds above.
FROM scratch AS runtime
COPY --from=daemon-builder /ssebench-daemon /ssebench/ssebench-daemon
COPY --from=entrypoint-builder /entrypoint /usr/local/bin/entrypoint


# The agent's tree gets a git history of its own. Dropping the project's here keeps
# it out of the layer that the copy below makes, where deleting it later would not.
FROM case-image AS case-image-builder
ARG SOURCE_DIR
RUN find "${SOURCE_DIR}" -name .git -type d -prune -exec rm -rf {} +

FROM case-image
ARG SOURCE_DIR
# The task's language, from its validated config: setup-source.sh checks Node,
# Java, C# and Python tasks.
ARG LANGUAGE=""

# Stash original source as a root-only snapshot, re-populate owned by model (uid 1000)
RUN mv "${SOURCE_DIR}" /ssebench-repo && chmod 700 /ssebench-repo && chmod 700 /ssebench
COPY --from=case-image-builder --chown=1000:1000 ${SOURCE_DIR}/ ${SOURCE_DIR}/

# Create model user and init clean git repo
COPY --chmod=755 images/common/ /tmp/image-setup/
RUN /tmp/image-setup/setup-source.sh "${SOURCE_DIR}" "${LANGUAGE}" && \
    rm -r /tmp/image-setup

# OpenCode runs as the agent's user, so nothing here may leave it state it
# cannot write: its tool output, temporary files and plugin installs.
COPY --from=opencode-downloader /usr/local/bin/opencode /usr/local/bin/rg /usr/local/bin/
COPY --from=opencode-config --chown=1000:1000 /home/model/ /home/model/

# The web UI's assistant is another OpenCode, with a user of its own, so that it
# loads nothing the agent left and the agent cannot read its conversations or key.
COPY --chmod=755 images/sandbox/assistant/start.sh /usr/local/bin/ssebench-assistant
RUN --mount=type=bind,source=images/sandbox/assistant,target=/tmp/assistant \
    useradd --system --user-group --no-create-home --home-dir /home/sse-assistant \
        --shell /bin/sh sse-assistant && \
    install -d -m 0700 -o sse-assistant -g sse-assistant /home/sse-assistant \
        /home/sse-assistant/.config /home/sse-assistant/.config/opencode && \
    cd /home/sse-assistant/.config/opencode && \
    sed "s|@SOURCE_DIR@|${SOURCE_DIR}|g" /tmp/assistant/instructions.md > AGENTS.md && \
    sed "s|@SOURCE_DIR@|${SOURCE_DIR}|g" /tmp/assistant/opencode.json > opencode.json && \
    chown sse-assistant:sse-assistant AGENTS.md opencode.json && chmod 0600 AGENTS.md opencode.json

COPY --from=python-builder /root/.local/share/uv/python /root/.local/share/uv/python
COPY --from=python-builder /evaluator /evaluator
COPY --from=python-builder /ssebench/mcp /ssebench/mcp
# Root-owned and not writable by the agent, so a plugin's code cannot be
# tampered with before a grading-phase plugin runs it as root.
COPY --from=python-builder /plugins /plugins
COPY --from=runtime /ssebench/ssebench-daemon /ssebench/ssebench-daemon

COPY --from=runtime /usr/local/bin/entrypoint /usr/local/bin/entrypoint
# Whether the entrypoint gives the agent its settings (--agent-setting); the CLI
# refuses settings for an image without the label, whose entrypoint would ignore
# them. A runtime image without the label passes AGENT_SETTINGS=0.
ARG AGENT_SETTINGS=1
LABEL ssebench.agent-settings="${AGENT_SETTINGS}"
ENTRYPOINT [ "/usr/local/bin/entrypoint" ]
