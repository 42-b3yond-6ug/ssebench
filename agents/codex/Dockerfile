# Codex installs from npm and runs on Node. It gets a Node of its own under
# /opt/codex, off PATH, so it neither replaces nor is shadowed by the Node that a
# task's case image installs (base-generic-node), and adds no Node to the tasks
# of other languages.
FROM node:22.23.5-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS codex-installer
ARG CODEX_VERSION=0.159.2
RUN npm install --global --prefix /opt/codex --no-audit --no-fund "@openai/codex@${CODEX_VERSION}" && \
    cp /usr/local/bin/node /opt/codex/bin/node && \
    rm /opt/codex/bin/codex && \
    printf '#!/bin/sh\nexec /opt/codex/bin/node /opt/codex/lib/node_modules/@openai/codex/bin/codex.js "$@"\n' \
        > /opt/codex/codex && \
    chmod 755 /opt/codex/codex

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
