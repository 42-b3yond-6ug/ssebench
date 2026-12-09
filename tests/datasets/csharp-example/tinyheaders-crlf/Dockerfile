ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-dotnet:1.3.0

# The project is written for this fixture, so it is copied from the task
# folder instead of cloned. Its global.json picks SDK 8 rather than the default
# SDK 10. The project's .gitignore lists bin/ and obj/, so the build output
# stays out of the commit.
COPY project /src/tinyheaders
WORKDIR /src/tinyheaders
RUN git config --global user.name "tmp" && \
    git config --global user.email "tmp@example.com" && \
    git init && git add --all && git commit -m "buggy commit"

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports
COPY sse/reference /ssebench/reference
COPY sse/hints.yaml /ssebench/hints.yaml

# Restore every package that the scripts use into the shared global packages
# folder, the test project's and the proof of concept's included, by running
# the scripts once: at run time NuGet is offline. They run on a copy, so bin/
# and obj/ stay out of the tree.
RUN chmod +x /ssebench/scripts/*.sh && \
    cp -r /src/tinyheaders /tmp/warm && \
    cd /tmp/warm && \
    /ssebench/scripts/test.sh && \
    cp -r /ssebench/pocs /tmp/warm-poc && \
    { /ssebench/scripts/run.sh /tmp/warm-poc/Program.cs; test $? -eq 1; } && \
    rm -rf /tmp/warm /tmp/warm-poc
