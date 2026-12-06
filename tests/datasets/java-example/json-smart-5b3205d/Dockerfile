ARG SSEBENCH_REGISTRY=ghcr.io/42-b3yond-6ug/ssebench
FROM ${SSEBENCH_REGISTRY}/base-generic-jvm:1.3.0

WORKDIR /src/json-smart

# json-smart 2.4 targets Java 8, so the scripts build and test it with JDK 8.
# Every plugin and dependency that they use, the test provider included, is
# fetched here: at run time Maven is offline. The project's .gitignore lists
# target/, so the build output stays out of the commit.
RUN git clone https://github.com/netplex/json-smart-v2.git /src/json-smart && \
    cd /src/json-smart && \
    git checkout 4d2c271e2ef39204cc2d32eb2c70a090d3671cb4 && \
    git config --global user.name "tmp" && \
    git config --global user.email "tmp@example.com" && \
    rm -rf .git && git init && git add --all && git commit -m "buggy commit" && \
    cd json-smart && \
    export JAVA_HOME=/opt/java/temurin-8 PATH="/opt/java/temurin-8/bin:$PATH" && \
    mvn -B -q test org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath -Dmdep.outputFile=target/classpath.txt && \
    rm -rf target

COPY sse/config.yaml /ssebench/config.yaml
COPY sse/build.sh /ssebench/scripts/build.sh
COPY sse/run.sh /ssebench/scripts/run.sh
COPY sse/test.sh /ssebench/scripts/test.sh
COPY sse/diffs /ssebench/diffs
COPY sse/pocs /ssebench/pocs
COPY sse/reports /ssebench/reports

RUN chmod +x /ssebench/scripts/*.sh
