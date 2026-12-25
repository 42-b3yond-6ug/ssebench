ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-python:1.3.0

# The project is written for this fixture, so it is copied from the task
# folder instead of cloned. Its .gitignore lists what Python and pytest write.
COPY project /src/tinynotice
WORKDIR /src/tinynotice
RUN git config --global user.name "tmp" && \
    git config --global user.email "tmp@example.com" && \
    git init && git add --all && git commit -m "buggy commit"

# Only the project's dependencies, its tests' included: the scripts import the
# project itself from the tree they run in. At run time pip has no network and
# site-packages is read-only.
RUN pip install markupsafe==3.0.3 pytest==8.4.2

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports
COPY sse/reference /ssebench/reference
COPY sse/hints.yaml /ssebench/hints.yaml
RUN chmod +x /ssebench/scripts/*.sh
