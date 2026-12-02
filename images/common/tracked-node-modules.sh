#!/bin/sh
# tracked-node-modules.sh <SOURCE_DIR>: list the paths that the git repository
# in SOURCE_DIR tracks in a node_modules directory, or as one (a symbolic link),
# at any depth.
set -e

git -C "${1:?Usage: tracked-node-modules.sh <SOURCE_DIR>}" ls-files -- \
	':(glob)**/node_modules' ':(glob)**/node_modules/**'
