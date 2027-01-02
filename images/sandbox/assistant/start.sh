#!/bin/sh
# Starts OpenCode for the web UI's assistant, as the user sse-assistant.
#
# The web UI writes two lines to standard input, the server's password and its
# configuration, which holds a proxy key: an argument shows in the process
# list, and not every backend can pass variables. It reads the port from
# OpenCode's first line of output. Standard input stays open as long as the
# web UI wants the server, which ends with it, so none is left behind when the
# web UI stops or is killed.
#
# The agent works in the same container. Nothing it can write may decide what
# runs here: not its home, not the project's configuration, and no directory
# of its own on the PATH. So OpenCode starts in the assistant's home, which is
# then the directory of every session: whatever its settings, it loads plugins
# and instructions from a session's directory and those above it.
set -u
umask 077

# The run's key is not the assistant's. Starting over also takes it out of
# /proc, where the assistant's commands could read it.
if [ -n "${SSE_API_KEY+set}" ]; then
	unset SSE_API_KEY
	exec /bin/sh "$0"
fi

IFS= read -r OPENCODE_SERVER_PASSWORD && IFS= read -r OPENCODE_CONFIG_CONTENT || exit 1
export OPENCODE_SERVER_PASSWORD OPENCODE_CONFIG_CONTENT
exec 3<&0 </dev/null

image_path=$PATH
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

# Whether nobody but root can change what is in the directory $1, a path without links.
only_root_writes() {
	at=$1
	while :; do
		[ -n "$(find "$at" -maxdepth 0 -type d -user 0 ! -perm /022 2>/dev/null)" ] || return 1
		[ "$at" != / ] || return 0
		at=$(dirname "$at")
	done
}

# The image's toolchains, such as /usr/local/go/bin.
path=
IFS=:
for dir in $image_path; do
	case $dir in /*) ;; *) continue ;; esac
	dir=$(readlink -f "$dir") || continue
	if only_root_writes "$dir"; then path=${path:+$path:}$dir; fi
done
unset IFS
PATH=${path:-$PATH}
export PATH

unset XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME
export HOME=/home/sse-assistant USER=sse-assistant LOGNAME=sse-assistant
export TMPDIR="$HOME/tmp"
mkdir -p "$TMPDIR" && cd "$HOME" || exit 1

# A project's opencode.json, .opencode/ and AGENTS.md, and its skills.
export OPENCODE_DISABLE_PROJECT_CONFIG=1 OPENCODE_DISABLE_EXTERNAL_SKILLS=1 OPENCODE_DISABLE_CLAUDE_CODE=1
export OPENCODE_PURE=1 OPENCODE_DISABLE_DEFAULT_PLUGINS=1
# A run's container does not reach the internet.
export OPENCODE_DISABLE_AUTOUPDATE=1 OPENCODE_DISABLE_MODELS_FETCH=1 OPENCODE_DISABLE_LSP_DOWNLOAD=1

/usr/local/bin/opencode serve --hostname 0.0.0.0 --port 0 --print-logs 3<&- &
server=$!
{
	while read -r _; do :; done
	kill "$server"
} <&3 >/dev/null 2>&1 &
watcher=$!
exec 3<&-
wait "$server"
status=$?
kill "$watcher" 2>/dev/null
exit "$status"
