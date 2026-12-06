ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-jvm:1.3.0

# The project is written for this fixture, so it is copied from the task
# folder instead of cloned. It targets Java 17, and the scripts build and test
# it with JDK 17 rather than the default JDK 21. Every plugin and dependency
# that they use, the test provider included, is fetched here: at run time
# Maven is offline. The project's .gitignore lists target/, so the build output
# stays out of the commit.
COPY project /src/tinystore
WORKDIR /src/tinystore
RUN git config --global user.name "tmp" && \
    git config --global user.email "tmp@example.com" && \
    git init && git add --all && git commit -m "buggy commit" && \
    export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH" && \
    mvn -B -q test && \
    rm -rf target

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports

RUN chmod +x /ssebench/scripts/*.sh
