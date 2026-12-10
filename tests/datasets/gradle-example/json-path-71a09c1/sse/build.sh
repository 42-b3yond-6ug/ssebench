#!/bin/bash
set -euo pipefail

# The project's Gradle, 7.4.2, runs on JDK 17 at the newest; the agent's shell
# has JDK 21.
export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH"

./gradlew :json-path:jar
# Stage the jars that run.sh starts the proof of concept with.
./gradlew -I /ssebench/harness/runtime.gradle :json-path:stageRuntime
