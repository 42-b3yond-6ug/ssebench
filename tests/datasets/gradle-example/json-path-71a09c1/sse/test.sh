#!/bin/bash
set -euo pipefail

export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH"

/ssebench/scripts/build.sh

./gradlew :json-path:test
