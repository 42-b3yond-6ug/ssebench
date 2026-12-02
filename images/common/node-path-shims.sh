#!/bin/sh
# node-path-shims.sh <SOURCE_DIR>: list the command shims in the node_modules/.bin
# directories under SOURCE_DIR, at any depth, that set NODE_PATH to a directory
# in SOURCE_DIR.
set -e

source=${1:?Usage: node-path-shims.sh <SOURCE_DIR>}
find "$source" -path '*/node_modules/.bin/*' -type f -exec grep -l -F -e "$source/" {} + 2>/dev/null |
	while IFS= read -r shim; do
		if grep -q 'NODE_PATH' "$shim"; then
			echo "$shim"
		fi
	done
