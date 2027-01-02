# Stage 1: pi and the Node.js it runs on, self-contained under /opt/pi. The
# task image may ship its own Node.js, so pi's is never installed system-wide
# nor put on PATH, where the commands the agent runs would find it.
FROM node:24.24.0-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS pi
WORKDIR /opt/pi/lib
# The lockfile pins every transitive dependency; to bump pi, change
# package.json and run `npm install --package-lock-only --ignore-scripts`.
# Source maps and type declarations are nearly half of the packages, and Node
# never reads them.
COPY runtime/package.json runtime/package-lock.json ./
RUN npm ci --ignore-scripts --omit=dev --no-audit --no-fund && \
    find node_modules -type f \( -name '*.map' -o -name '*.d.ts' -o -name '*.d.mts' -o -name '*.d.cts' \) -delete && \
    mkdir -p /opt/pi/bin && \
    cp /usr/local/bin/node /opt/pi/bin/node && \
    printf '#!/bin/sh\nexec /opt/pi/bin/node /opt/pi/lib/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js "$@"\n' > /opt/pi/bin/pi && \
    chmod +x /opt/pi/bin/pi && \
    /opt/pi/bin/pi --version

# Stage 2: the agent image
FROM ssebench-agent

COPY --from=pi /opt/pi /opt/pi

# The wrapper is a member of the uv workspace at the repository root, so /app
# holds the workspace files it needs (from the `workspace` build context) in the
# repository layout.
RUN mkdir -p /app/agents/pi/pi-sse && chown -R model:model /app
WORKDIR /app/agents/pi/pi-sse

COPY --from=workspace --chown=model:model pyproject.toml uv.lock /app/
COPY --from=workspace --chown=model:model sdk/python/pyproject.toml sdk/python/README.md /app/sdk/python/
COPY --from=workspace --chown=model:model sdk/python/sse/ /app/sdk/python/sse/
COPY --chown=model:model pi-sse/ /app/agents/pi/pi-sse

# Install the wrapper's environment, Python included, now: at run time the
# container reaches the LiteLLM proxy only.
USER model
RUN HOME=/home/model uv sync --frozen --no-dev --package pi-sse
USER root

CMD ["./run.sh"]
