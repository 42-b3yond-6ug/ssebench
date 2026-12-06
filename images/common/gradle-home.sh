#!/bin/sh
# Make the Gradle home that the runner and the agent each start from, out of
# the shared one that the case image's builds filled as root
# (GRADLE_USER_HOME, which base-generic-jvm sets).
#
# The shared home is read-only to them, and Gradle cannot use a home it cannot
# write: the wrapper and the dependency cache take lock files beside what they
# read. So each user gets a home of its own: the daemon copies this template
# into a new home for every session, and setup-source.sh into the agent's. It
# holds:
#
# - the shared home's gradle.properties;
# - for every distribution a wrapper downloaded, the directory that the wrapper
#   looks in, with the marker of a finished download and a link to the
#   unpacked distribution, so the wrapper runs it in place offline;
# - an init script that turns on offline mode: without a network, a dynamic
#   version (1.+) or a snapshot whose cache entry has expired fails to resolve.
#
# Dependencies come from the shared home's cache, which the daemon and the
# entrypoint name in GRADLE_RO_DEP_CACHE. Gradle uses a read-only cache
# without its lock files.
set -e

TEMPLATE="${1:?Usage: gradle-home.sh <TEMPLATE>}"
shared="${GRADLE_USER_HOME:-}"
[ -n "$shared" ] && [ -d "$shared" ] || exit 0

if [ -d "$shared/caches/modules-2" ]; then
	find "$shared/caches/modules-2" \( -name '*.lock' -o -name gc.properties \) -type f -delete
fi

mkdir -p "$TEMPLATE/init.d"
if [ -f "$shared/gradle.properties" ]; then
	cp "$shared/gradle.properties" "$TEMPLATE/gradle.properties"
fi
echo 'gradle.startParameter.offline = true' >"$TEMPLATE/init.d/ssebench-offline.gradle"

for marker in "$shared"/wrapper/dists/*/*/*.ok; do
	[ -f "$marker" ] || continue
	dist="${marker%/*}"
	own="$TEMPLATE/${dist#"$shared"/}"
	mkdir -p "$own"
	: >"$own/${marker##*/}"
	for entry in "$dist"/*/; do
		[ -d "$entry" ] || continue
		entry="${entry%/}"
		ln -s "$entry" "$own/${entry##*/}"
	done
done
