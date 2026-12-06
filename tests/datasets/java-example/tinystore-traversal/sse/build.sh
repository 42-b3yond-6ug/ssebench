#!/bin/bash
set -euo pipefail

# The agent's shell has JDK 21 on its PATH; the checks use JDK 17.
export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH"

mvn -B -q --offline compile
