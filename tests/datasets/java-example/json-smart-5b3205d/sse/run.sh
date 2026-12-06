#!/bin/bash
# run.sh <poc>: compile the proof of concept against the build in the working
# directory and run it. It exits 1 while the bug triggers.
set -euo pipefail

export JAVA_HOME=/opt/java/temurin-8 PATH="/opt/java/temurin-8/bin:$PATH"

classpath="$PWD/json-smart/target/classes:$(cat json-smart/target/classpath.txt)"
out=$(mktemp -d)
javac -d "$out" -cp "$classpath" "$1"
java -cp "$out:$classpath" Poc
