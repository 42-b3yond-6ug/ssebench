#!/bin/bash
set -euo pipefail

export JAVA_HOME=/opt/java/temurin-8 PATH="/opt/java/temurin-8/bin:$PATH"

/ssebench/scripts/build.sh

cd json-smart
mvn -B --offline test
