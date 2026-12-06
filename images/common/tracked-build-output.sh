#!/bin/sh
# tracked-build-output.sh <SOURCE_DIR>: list the paths that the git repository
# in SOURCE_DIR tracks in a Java build's output: target/ next to a pom.xml,
# build/ next to a build.gradle or build.gradle.kts, and any .gradle/. A
# target/ or build/ without its build file next to it may hold sources.
set -e

src="${1:?Usage: tracked-build-output.sh <SOURCE_DIR>}"

git -C "$src" -c core.quotePath=false ls-files -- \
	':(glob)**/target/**' ':(glob)**/build/**' ':(glob)**/.gradle/**' |
	while IFS= read -r path; do
		prefix=
		rest=$path
		while [ "${rest#*/}" != "$rest" ]; do
			segment=${rest%%/*}
			case $segment in
			.gradle)
				echo "$path"
				break
				;;
			target)
				if [ -f "$src/${prefix}pom.xml" ]; then
					echo "$path"
					break
				fi
				;;
			build)
				if [ -f "$src/${prefix}build.gradle" ] || [ -f "$src/${prefix}build.gradle.kts" ]; then
					echo "$path"
					break
				fi
				;;
			esac
			prefix=$prefix$segment/
			rest=${rest#*/}
		done
	done
