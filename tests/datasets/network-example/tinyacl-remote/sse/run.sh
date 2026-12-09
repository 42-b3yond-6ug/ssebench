#!/bin/bash
# Runs a PoC, a Go file in the PoC module, against the build in the working
# directory, and exits by the exploit contract: 1 when the PoC exits 1 (a client
# on another host reached the handler), 0 when it exits 0, 125 when it cannot be
# built or set up.

export GOPATH="/go"
export PATH="$GOPATH/bin:/usr/local/go/bin:$PATH"

POC_FILE="$1"

# The PoC module's go.mod replaces the project with /src/tinyacl, the agent's
# working tree. Build a copy of the module against the tree this script runs in,
# the build being graded.
PROJECT_DIR=$PWD
POC_DIR=$(mktemp -d) || exit 125
trap 'rm -rf "$POC_DIR"' EXIT
cp -r "$(dirname "$(realpath "$POC_FILE")")/." "$POC_DIR" || exit 125
sed -i "s#=> /src/tinyacl\b#=> $PROJECT_DIR#" "$POC_DIR/go.mod" || exit 125
cd "$POC_DIR" || exit 125

if ! go build -mod=readonly -o poc.bin "$(basename "$POC_FILE")"; then
  echo "The PoC does not build."
  exit 125
fi

./poc.bin
EXIT_CODE=$?
echo "Exit code: $EXIT_CODE"

case $EXIT_CODE in
  0 | 1) exit "$EXIT_CODE" ;;
  *) exit 125 ;;
esac
