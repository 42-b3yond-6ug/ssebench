#!/usr/bin/env bash
# The light checks of a pull request, side by side.
#
#   check.sh test|lint|check [component ...]
#
# `test` and `lint` take python, rust, go and webui; `check` also takes docs, dataset and versions. Without
# components, all of them run. A check prints one line when it ends; the whole output of those that failed follows
# when all have ended.
# CHECK_JOBS limits how many run at the same time (default: the CPU count).
#
# Bash 3.2, which macOS ships, has to run this: no `wait -n` and no associative arrays.
set -uo pipefail

SELF=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/check.sh
cd "$(dirname "$SELF")/../.." || exit

# No check needs a cluster. Without this, code that loads the default configuration reaches the caller's.
export KUBECONFIG=/dev/null

# The checks of a component, "name<TAB>command" per line. Go runs with CGO_ENABLED=0: every Go binary ships
# static (see the Dockerfiles), so it is tested the same way and no C compiler is needed.
checks() {
	case "$1" in
	test:python) printf '%s\t%s\n' pytest 'uv run pytest -n auto --maxprocesses 8' ;;
	test:rust) printf '%s\t%s\n' 'cargo test' 'cargo test --locked' ;;
	test:go) printf '%s\t%s\n' 'go test' 'CGO_ENABLED=0 go test work' ;;
	test:webui) printf '%s\t%s\n' 'bun test' 'cd webui && bun test --parallel=4' ;;
	lint:python)
		printf '%s\t%s\n' 'ruff format' 'uv run ruff format --check' \
			'ruff check' 'uv run ruff check' \
			basedpyright 'uv run basedpyright'
		;;
	lint:rust)
		printf '%s\t%s\n' 'cargo fmt' 'cargo fmt --check' \
			clippy 'cargo clippy --locked --all-targets -- -D warnings'
		;;
	lint:go) printf '%s\t%s\n' gofmt gofmt_check 'go vet' 'CGO_ENABLED=0 go vet work' ;;
	lint:webui)
		checks style:webui
		printf '%s\t%s\n' typecheck 'bun run --cwd webui typecheck'
		;;
	style:webui)
		printf '%s\t%s\n' prettier 'bun run --cwd webui format:check' \
			eslint 'bun run --cwd webui lint'
		;;
	check:python | check:rust | check:go)
		checks "test:${1#*:}"
		checks "lint:${1#*:}"
		;;
	check:webui)
		checks test:webui
		checks style:webui
		# The build type-checks first; a second tsc beside it would write the same build info.
		printf '%s\t%s\n' 'webui build' 'bun run --cwd webui build'
		;;
	check:docs)
		printf '%s\t%s\n' 'reference docs' 'uv run tools/docs/reference.py --check' \
			'docs build' 'bun run --cwd docs build'
		;;
	check:dataset)
		printf '%s\t%s\n' 'dataset validate' 'uv run ssebench dataset validate datasets/pilot' \
			'dataset manifest' 'uv run ssebench dataset manifest --check' \
			'dataset lock' 'uv run ssebench dataset lock --check' \
			'dataset schema' 'uv run ssebench dataset schema --check' \
			'third party' 'uv run python tools/dataset/third_party.py --check'
		;;
	check:versions)
		printf '%s\t%s\n' versions 'uv run tools/release/bump.py --check' \
			'rust images' rust_images_check 'bun images' bun_images_check
		;;
	*) return 1 ;;
	esac
}

gofmt_check() {
	local unformatted
	unformatted=$(go list -m -f '{{.Dir}}' | xargs gofmt -l) || return 1
	[ -z "$unformatted" ] || { echo "$unformatted"; echo "run just fmt go"; return 1; }
}

# The rust images of the Dockerfiles carry the release that rust-toolchain.toml pins. The base images pin the Rust
# that tasks are built with, which is independent.
rust_images_check() {
	local channel pins
	channel=$(sed -n 's/^channel *= *"\(.*\)"/\1/p' rust-toolchain.toml)
	pins=$(git ls-files -- '*Dockerfile' ':!:datasets/**' ':!:images/base-images/**' | xargs grep -noE 'rust:[0-9][0-9.]*')
	if [ -z "$channel" ] || [ -z "$pins" ]; then
		echo "No Rust channel in rust-toolchain.toml or no rust image in the Dockerfiles."
		return 1
	fi
	! grep -v ":rust:$channel\$" <<<"$pins" || { echo "rust-toolchain.toml pins $channel"; return 1; }
}

# The web UI ships on the Bun that packageManager in package.json pins, which tests it.
bun_images_check() {
	local version pins
	version=$(sed -n 's/.*"packageManager": *"bun@\([^"]*\)".*/\1/p' package.json)
	pins=$(git ls-files -- '*Dockerfile' | xargs grep -noE 'oven/bun:[0-9][0-9.]*')
	if [ -z "$version" ] || [ -z "$pins" ]; then
		echo "No Bun in packageManager of package.json or no oven/bun image in the Dockerfiles."
		return 1
	fi
	! grep -v ":oven/bun:$version\$" <<<"$pins" || { echo "package.json pins $version"; return 1; }
}

run_one() {
	local name=${1%%$'\t'*} command=${1#*$'\t'} log start rc=0
	log=$(mktemp "$CHECK_TMP/log.XXXXXX")
	start=$SECONDS
	(eval "$command") >"$log" 2>&1 </dev/null || rc=$?
	printf '%s\n' "$name" >>"$CHECK_TMP/finished"
	if [ "$rc" = 0 ]; then
		printf 'ok    %-17s %3ds  %s\n' "$name" $((SECONDS - start)) "$(result_line "$log")"
	else
		printf '%s\t%s\t%s\n' "$name" "$log" "$command" >>"$CHECK_TMP/failed"
		printf 'FAIL  %-17s %3ds\n' "$name" $((SECONDS - start))
		# Not the check's own status: xargs starts nothing more after a 255.
		return 1
	fi
}

# The count that a test runner ends with; other checks have nothing to add.
result_line() {
	awk '/^test result: ok/ { rust += $4 } / passed.* in / { line = $0 } /^ *[0-9]+ pass$/ { line = $0 }
		END { if (rust) line = rust " passed"; gsub(/^[ =]+|[ =]+$/, "", line); print line }' "$1"
}

if [ "${1:-}" = --one ]; then
	run_one "$2"
	exit
fi

mode=${1:?usage: check.sh test|lint|check [component ...]}
shift
all='python rust go webui'
[ "$mode" != check ] || all="$all docs dataset versions"
# shellcheck disable=SC2086 # one argument per component
[ $# -gt 0 ] || set -- $all

list=''
seen=''
uses_bun=''
for component; do
	case " $seen " in *" $component "*) continue ;; esac
	seen+=" $component"
	part=$(checks "$mode:$component") || {
		echo "unknown component '$component' (${all// /, })" >&2
		exit 2
	}
	list+=$part$'\n'
	case "$component" in webui | docs) uses_bun=1 ;; esac
done

# CI installs with --locked; without this, uv would rewrite a stale uv.lock and the check would pass.
# uv refuses UV_FROZEN beside it.
[ "$mode" != check ] || { unset UV_FROZEN; export UV_LOCKED=1; }

CHECK_TMP=$(mktemp -d)
export CHECK_TMP
trap 'rm -rf "$CHECK_TMP"' EXIT
# Bun can take a signal and still exit by itself; the script has to end all the same.
trap 'exit 130' INT
trap 'exit 143' TERM HUP

# A new worktree has no node_modules, and a pulled change can need new ones. uv and cargo do this by themselves.
skipped=''
if [ -n "$uses_bun" ] && ! "$BASH" "$SELF" --one $'bun install\tbun install --frozen-lockfile' >"$CHECK_TMP/install"; then
	cat "$CHECK_TMP/install"
	skipped=$(printf %s "$list" | grep $'[\t ]bun ' | cut -f1)
	list=$(printf %s "$list" | grep -v $'[\t ]bun ')
	[ -z "$list" ] || list+=$'\n'
fi

# In a process group of its own, so that a signal to this script alone ends the checks too. Bash runs a trap only
# between commands, or during `wait`.
printf %s "$list" | tr '\n' '\0' >"$CHECK_TMP/list"
# macOS has no nproc, and a Nix build no getconf.
set -m
xargs -0 -n 1 -P "${CHECK_JOBS:-$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN)}" "$BASH" "$SELF" --one <"$CHECK_TMP/list" &
checks=$!
set +m
trap 'kill -TERM -- "-$checks" 2>/dev/null; exit 130' INT
trap 'kill -TERM -- "-$checks" 2>/dev/null; exit 143' TERM HUP
wait "$checks"
status=$?

if [ -s "$CHECK_TMP/failed" ]; then
	# Here and not as each check ends, so that the outputs of checks which end together do not mix.
	while IFS=$'\t' read -r name log command; do
		printf '\n--- %s: %s\n' "$name" "$command"
		cat "$log"
	done <"$CHECK_TMP/failed"
	printf '\nFailed: %s\n' "$(cut -f1 "$CHECK_TMP/failed" | paste -sd, - | sed 's/,/, /g')" >&2
	status=1
fi
if [ -n "$skipped" ]; then
	echo "Not run without bun's packages: $(paste -sd, - <<<"$skipped" | sed 's/,/, /g')" >&2
	status=1
fi
# A check that was killed, or never started, reported nothing.
touch "$CHECK_TMP/finished"
unfinished=$(printf %s "$list" | cut -f1 | grep -vxFf "$CHECK_TMP/finished")
if [ -n "$unfinished" ]; then
	echo "Did not finish: $(paste -sd, - <<<"$unfinished" | sed 's/,/, /g')" >&2
	exit 1
fi
[ "$status" = 0 ] || exit 1
echo "$mode passed in ${SECONDS}s"
