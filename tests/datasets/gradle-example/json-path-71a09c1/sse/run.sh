#!/bin/bash
# run.sh <poc>: compile the proof of concept against the build in the working
# directory and run it. It exits 1 while the bug triggers.
set -euo pipefail

classpath=$(cat json-path/build/poc-classpath.txt)
classes=$(mktemp -d)
javac -d "$classes" -cp "$classpath" "$1"
java -cp "$classes:$classpath" Poc
