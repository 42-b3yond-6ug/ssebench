#!/bin/bash

POC_FILE="$1"

# The PoC module's go.mod replaces the project with /src/submariner-operator, the agent's working
# tree, and the PoC reads a file of the project by that path. Run a copy of the module against the
# tree this script runs in, the build being graded.
PROJECT_DIR=$PWD
POC_DIR=$(mktemp -d)
trap 'rm -rf "$POC_DIR"' EXIT
cp -r "$(dirname "$(realpath "$POC_FILE")")/." "$POC_DIR"
sed -i "s#=> /src/submariner-operator\b#=> $PROJECT_DIR#" "$POC_DIR/go.mod"
sed -i "s#\"/src/submariner-operator/#\"$PROJECT_DIR/#" "$POC_DIR"/*.go
POC_BASENAME=$(basename "$POC_FILE")

cd "$POC_DIR"

OUTPUT=$(go run -mod=readonly "$POC_BASENAME" 2>&1)
EXIT_CODE=$?

echo "$OUTPUT"

exit $EXIT_CODE