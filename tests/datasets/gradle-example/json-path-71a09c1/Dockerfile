ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-jvm:1.3.0

# The project builds with its wrapper. tests/agents/test_gradle.py also runs a
# gradle installed as a project without a wrapper would install it.
RUN install-gradle 8.14.8

WORKDIR /src/json-path

RUN git clone https://github.com/json-path/JsonPath.git /src/json-path && \
    cd /src/json-path && \
    git checkout 900ebfe58f4c9e78b209401c642320ef332ba618 && \
    rm -rf .git && git init -q && git add --all && \
    git -c user.name=tmp -c user.email=tmp@example.com commit -q -m "buggy commit"

COPY sse/harness /ssebench/harness

# Fetch everything the scripts use into the shared Gradle home: the Gradle that
# the wrapper names, the build's plugins and every dependency of the build, the
# tests and the proof of concept. That Gradle, 7.4.2, runs on JDK 17 at the
# newest. Building a copy keeps build output out of the tree.
RUN export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH" && \
    cp -r /src/json-path /tmp/warm && \
    cd /tmp/warm && \
    ./gradlew -I /ssebench/harness/runtime.gradle :json-path:stageRuntime :json-path:test && \
    rm -rf /tmp/warm

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports

RUN chmod +x /ssebench/scripts/*.sh
