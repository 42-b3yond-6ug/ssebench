ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-node:1.2.0

# package.json pins packageManager pnpm@10.33.0; vitest 4 needs Node 20.19 or
# newer, and Node 22 is the LTS line of the commit's time.
RUN install-node 22.23.5 pnpm@10.33.0

WORKDIR /src/defu

# node_modules and dist are in the project's .gitignore, so the installed
# dependencies stay out of the commit and of the agent's diff.
RUN git clone https://github.com/unjs/defu.git /src/defu && \
    cd /src/defu && \
    git checkout d3ef16dabe861713192ba8679c5db8e0ac143f9b && \
    git config --global user.name "tmp" && \
    git config --global user.email "tmp@example.com" && \
    rm -rf .git && git init && git add --all && git commit -m "buggy commit" && \
    pnpm install --frozen-lockfile --config.extend-node-path=false

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports

RUN chmod +x /ssebench/scripts/*.sh
