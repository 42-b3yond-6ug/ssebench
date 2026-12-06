#!/bin/bash
set -euo pipefail

# The agent's shell has JDK 21 on its PATH; the checks use the JDK 8 of the case image.
export JAVA_HOME=/opt/java/temurin-8 PATH="/opt/java/temurin-8/bin:$PATH"

cd json-smart
mvn -B -q --offline compile org.apache.maven.plugins:maven-dependency-plugin:3.8.1:build-classpath -Dmdep.outputFile=target/classpath.txt
