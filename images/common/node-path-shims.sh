#!/bin/sh
# node-path-shims.sh <SOURCE_DIR>: list the commands in the node_modules/.bin
# directories under SOURCE_DIR, at any depth, whose file names SOURCE_DIR and
# NODE_PATH: a pnpm shim with extend-node-path on, or a launcher with an
# absolute NODE_PATH. A command that is a link (npm, Yarn Classic), or sits in a
# .bin that is a link, is judged by the file it resolves to, when that file is
# in SOURCE_DIR. Only literal paths are found: a launcher that computes
# NODE_PATH when it runs passes.
set -e

[ -n "${1:-}" ] || {
	echo "Usage: node-path-shims.sh <SOURCE_DIR>" >&2
	exit 2
}
# The shims hold the path that the install saw, which may differ from the
# argument in trailing slashes, "." or "..", or in links on the way.
source=$(realpath -s -m -- "$1")
physical=$(realpath -m -- "$1")

inside() {
	case "$1" in
	"$source"/* | "$physical"/*) return 0 ;;
	*) return 1 ;;
	esac
}

commands() {
	find "$source" -path '*/node_modules/.bin/*' \( -type f -o -type l \) -print
	find "$source" -path '*/node_modules/.bin' -type l -print |
		while IFS= read -r bin; do
			target=$(realpath -e -- "$bin" 2>/dev/null) || continue
			if inside "$target" && [ -d "$target" ]; then
				find "$target/" -mindepth 1 -maxdepth 1 \( -type f -o -type l \) -print
			fi
		done
}

# The source directory as a whole NODE_PATH entry, or a path in it. An entry
# ends at ":", a quote, or the end of the value, so /src/app@1.0.0 and
# /opt/src/app are other directories than /src/app.
before="(^|[=:\"'\`[:space:]])"
after="(/|[:;\"'\`[:space:]]|\$)"
named() {
	escaped=$(printf '%s\n' "$1" | sed 's/[][\.*^$+?(){}|]/\\&/g')
	printf '%s%s%s\n' "$before" "$escaped" "$after"
}
pattern_source=$(named "$source")
pattern_physical=$(named "$physical")

commands | sort -u |
	while IFS= read -r command; do
		file=$(realpath -e -- "$command" 2>/dev/null) || continue
		inside "$file" && [ -f "$file" ] || continue
		if grep -q -E -e "$pattern_source" -e "$pattern_physical" -- "$file" && grep -q 'NODE_PATH' -- "$file"; then
			echo "$command"
		fi
	done
