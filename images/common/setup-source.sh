#!/bin/sh
# Run as root after COPY --chown=1000:1000 has populated SOURCE_DIR.
set -e

SOURCE_DIR="${1:?Usage: setup-source.sh <SOURCE_DIR> [LANGUAGE]}"
# The task's language, as the CLI validated it; the checks at the end need it.
LANGUAGE="${2:-}"

# The agent runs as "model" (uid/gid 1000), created fresh: a base image's
# uid-1000 user (ubuntu in ubuntu:24.04) comes with groups such as sudo and adm.
for user in $( (getent passwd 1000 || true; getent passwd model || true) | cut -d: -f1 | sort -u); do
	userdel --remove "$user" 2>/dev/null || userdel "$user"
done
for group in $( (getent group 1000 || true; getent group model || true) | cut -d: -f1 | sort -u); do
	groupdel "$group"
done
groupadd -g 1000 model
useradd -u 1000 -g 1000 -M -d /home/model -s /bin/bash model
mkdir -p /home/model
chown -R model:model /home/model

# The daemon runs the task's build, PoC and test scripts as "sse-runner", a
# system user in a group of its own, so the code the agent writes never runs
# as root or as the agent.
if ! getent passwd sse-runner >/dev/null; then
	useradd --system --user-group --no-create-home --home-dir /nonexistent \
		--shell /usr/sbin/nologin sse-runner
fi
usermod -G "" sse-runner

# Neither user may change what a check uses: toolchains such as the Rust
# image's rustup and cargo directories are world-writable. Sticky temporary
# directories stay as they are.
find / -xdev \( -path /proc -o -path /sys -o -path /dev \) -prune -o \
	-perm -o+w ! -type l ! \( -type d -perm -1000 \) -exec chmod o-w {} +

"$(dirname "$0")/share-build-caches.sh"

# The Gradle home that the daemon copies for each of the runner's sessions;
# the agent gets its own copy here.
"$(dirname "$0")/gradle-home.sh" /etc/ssebench/gradle-home
if [ -d /etc/ssebench/gradle-home ]; then
	mkdir -p /home/model/.gradle
	cp -a /etc/ssebench/gradle-home/. /home/model/.gradle/
	chown -R model:model /home/model/.gradle
fi

# Parent of the run's results directory, which the CLI mounts at
# /var/lib/ssebench/results: only root may reach it.
install -d -m 0700 /var/lib/ssebench

find "${SOURCE_DIR}" -name ".git" -type d -exec rm -rf {} + 2>/dev/null || true

su model -c "
    git config --global user.name 'SSEBench Agent'
    git config --global user.email 'agent@ssebench.invalid'
    cd '${SOURCE_DIR}'
    git init
    git add -A
    git commit -m 'buggy commit'
"

# Installed packages and build output must stay out of the commit: the
# agent's diff and the patch that grading applies are taken against it, and a
# check copies the whole tree. A Node project's .gitignore lists node_modules,
# and a Java, C# or Python project's its build output, unless the case image's
# Dockerfile installed or built in a tree whose .gitignore does not.
case "${LANGUAGE}" in
java | csharp | python)
	tracked=$(su model -c "'$(dirname "$0")/tracked-build-output.sh' '${SOURCE_DIR}' '${LANGUAGE}'")
	if [ -n "${tracked}" ]; then
		echo "setup-source.sh: build output in ${SOURCE_DIR} is not git-ignored; add it to .gitignore in the case image:" >&2
		echo "${tracked}" | head -n 3 >&2
		exit 1
	fi
	;;
esac

case "${LANGUAGE}" in
python)
	# An editable install names SOURCE_DIR, so a check would import the project
	# from the agent's tree rather than from its own copy.
	installs=$("$(dirname "$0")/python-source-paths.sh" "${SOURCE_DIR}")
	if [ -n "${installs}" ]; then
		echo "setup-source.sh: Python imports from ${SOURCE_DIR} through an editable install; install only the project's dependencies in the case image:" >&2
		echo "${installs}" | head -n 3 >&2
		exit 1
	fi
	;;
typescript | javascript)
	tracked=$(su model -c "'$(dirname "$0")/tracked-node-modules.sh' '${SOURCE_DIR}'")
	if [ -n "${tracked}" ]; then
		echo "setup-source.sh: node_modules in ${SOURCE_DIR} is not git-ignored; add it to .gitignore in the case image:" >&2
		echo "${tracked}" | head -n 3 >&2
		exit 1
	fi
	# A check runs these shims in its copy of the tree, where a NODE_PATH that
	# names SOURCE_DIR would load modules from the agent's tree.
	shims=$("$(dirname "$0")/node-path-shims.sh" "${SOURCE_DIR}")
	if [ -n "${shims}" ]; then
		echo "setup-source.sh: command shims in ${SOURCE_DIR} set NODE_PATH to the source tree; install with pnpm's extend-node-path off:" >&2
		echo "${shims}" | head -n 3 >&2
		exit 1
	fi
	;;
esac
