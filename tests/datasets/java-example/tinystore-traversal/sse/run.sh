#!/bin/bash
# run.sh <poc>: compile the proof of concept against the build in the working
# directory and run it. It exits 1 while the bug triggers.
set -euo pipefail

export JAVA_HOME=/opt/java/temurin-17 PATH="/opt/java/temurin-17/bin:$PATH"

out=$(mktemp -d)
javac -d "$out" -cp target/classes "$1"
java -cp "$out:target/classes" Poc "$out"
