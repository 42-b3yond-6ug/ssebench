# Codex installs from npm, but only the installer needs Node: the package's
# codex.js picks the native binary of the platform, sets the two variables below
# and replaces itself with it, so /opt/codex/codex does the same in sh. Node also
# raises the soft limit on open files to the hard one at startup, which Codex and
# the commands it runs inherit, so the launcher raises it too. The voice files
# serve the interactive UI, which `codex exec` never starts.
FROM node:24.24.0-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS codex-installer
ARG CODEX_VERSION=0.174.0
RUN npm install --global --prefix /opt/codex --no-audit --no-fund "@openai/codex@${CODEX_VERSION}" && \
    root=/opt/codex/lib/node_modules/@openai/codex && \
    native="$(ls "${root}"/node_modules/@openai/codex-linux-*/vendor/*/bin/codex)" && \
    test -x "${native}" && \
    rm -r "$(dirname "${native}")/../codex-resources/voice" /opt/codex/bin && \
    printf '#!/bin/sh\nulimit -Sn "$(ulimit -Hn)"\nexport CODEX_MANAGED_BY_NPM=1 CODEX_MANAGED_PACKAGE_ROOT=%s\nexec %s "$@"\n' \
        "${root}" "${native}" > /opt/codex/codex && \
    chmod 755 /opt/codex/codex && \
    /opt/codex/codex --version

FROM ssebench-agent

# The wrapper is a member of the uv workspace at the repository root, so /app
# holds the workspace files it needs (from the `workspace` build context) in the
# repository layout.
RUN mkdir -p /app/agents/codex/codex-sse && chown -R model:model /app
WORKDIR /app/agents/codex/codex-sse

COPY --from=codex-installer /opt/codex /opt/codex
RUN ln -s /opt/codex/codex /usr/local/bin/codex

COPY --from=workspace --chown=model:model pyproject.toml uv.lock /app/
COPY --from=workspace --chown=model:model sdk/python/pyproject.toml sdk/python/README.md /app/sdk/python/
COPY --from=workspace --chown=model:model sdk/python/sse/ /app/sdk/python/sse/
COPY --chown=model:model codex-sse/ /app/agents/codex/codex-sse

# Install the wrapper's environment, Python included, now: at run time the
# container reaches the LiteLLM proxy only.
USER model
RUN HOME=/home/model uv sync --frozen --no-dev --package codex-sse
USER root

CMD ["./run.sh"]
