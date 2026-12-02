FROM ubuntu:noble-20260911@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3
ENV DEBIAN_FRONTEND=noninteractive
# build-essential and python3 are what node-gyp needs for native addons.
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  build-essential \
  ca-certificates \
  curl \
  git \
  jq \
  make \
  patch \
  pkg-config \
  procps \
  python3 \
  python3-pip \
  python3.12-venv \
  wget \
  xz-utils && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

# No Node is installed here: each task pins the Node and package-manager
# versions its project declares, with `install-node`, when its case image is
# built. /opt/node/current is the version installed last, and its commands are
# also linked into /usr/local/bin.
COPY --chmod=755 generic-node/install-node /usr/local/bin/install-node
ENV PATH="/opt/node/current/bin:$PATH"

# The package caches live outside any home directory, so the tool layer can
# let every user read what the case image fetched (share-build-caches.sh). At
# run time they are read-only and there is no network, so a check cannot
# install packages: the case image installs every dependency into the source
# tree. npm writes its logs to the home directory of whoever runs it, and
# makes no audit, funding or update requests; pnpm runs the version installed
# here instead of fetching the one that packageManager names. pnpm 10 reads
# its settings from npm_config_ variables and pnpm 11 only from pnpm_config_
# ones, so each pnpm setting is set in both forms; pnpm 11 calls
# managePackageManagerVersions=false pmOnFail=ignore.
ENV NODE_CACHE_DIR=/var/cache/node
ENV npm_config_cache=/var/cache/node/npm \
    npm_config_logs_dir=\${HOME}/.npm/_logs \
    npm_config_store_dir=/var/cache/node/pnpm-store \
    pnpm_config_store_dir=/var/cache/node/pnpm-store \
    YARN_CACHE_FOLDER=/var/cache/node/yarn \
    npm_config_audit=false \
    npm_config_fund=false \
    npm_config_update_notifier=false \
    npm_config_manage_package_manager_versions=false \
    pnpm_config_pm_on_fail=ignore

# By default pnpm writes the absolute path of the tree it installs into the
# NODE_PATH of every command shim in node_modules/.bin. The checks run on
# copies of the tree, where that path names the agent's own tree. A project's
# pnpm-workspace.yaml overrides these variables, so case images also pass
# --config.extend-node-path=false to pnpm install, and the tool layer refuses
# a tree whose shims still do it.
ENV npm_config_extend_node_path=false \
    pnpm_config_extend_node_path=false

# SSE-Bench Shared Assets (ver 1.0)
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.12.20@sha256:100047e74f30778ab704942321a09750d6158739573ff58bf3924085cc6cd2d8 /uv /uvx /bin/
