#!/bin/bash
# run.sh <poc>: run the proof of concept, a single Java source file, against
# the jars that build.sh staged. It exits 1 while the bug triggers.
set -euo pipefail

java -cp 'json-path/build/runtime/*' "$1"
