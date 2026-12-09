#!/bin/bash
# run.sh <poc>: build the proof of concept, a Program.cs in the PoC project,
# against the tree in the working directory and run it. It exits by the
# exploit contract: 1 when the bug triggers, 0 when it does not, 2 when the
# PoC's own setup fails, 125 when the PoC does not build.

POC_DIR=$(dirname "$(realpath "$1")")
out=$(mktemp -d) || exit 125
trap 'rm -rf "$out"' EXIT

# The PoC project builds against TINYHEADERS_SOURCE, the build under test.
export TINYHEADERS_SOURCE=$PWD
if ! dotnet build "$POC_DIR/poc.csproj" -nologo -v q -o "$out"; then
  echo "The PoC does not build."
  exit 125
fi

dotnet "$out/poc.dll"
code=$?
echo "Exit code: $code"
case $code in
0 | 2) exit "$code" ;;
*) exit 1 ;;
esac
