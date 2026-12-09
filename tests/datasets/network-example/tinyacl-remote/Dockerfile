ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-go:1.0.0

ENV GOPATH="/go"
ENV PATH="$GOPATH/bin:/usr/local/go/bin:$PATH"

# The project is written for this fixture, so it is copied from the task
# folder instead of cloned.
COPY project /src/tinyacl
WORKDIR /src/tinyacl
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

RUN cd /ssebench/pocs && \
    go mod init poc-tinyacl && \
    go mod edit -require example.com/tinyacl@v0.0.0 -replace example.com/tinyacl=/src/tinyacl && \
    go mod tidy

RUN chmod +x /ssebench/scripts/*.sh
