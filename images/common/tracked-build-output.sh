#!/bin/sh
# tracked-build-output.sh <SOURCE_DIR> <LANGUAGE>: list the paths that the git
# repository in SOURCE_DIR tracks in the build output of a java, csharp or
# python project.
#
# - java: target/ next to a pom.xml, build/ next to a build.gradle or
#   build.gradle.kts, and any .gradle/.
# - csharp: bin/ and obj/ next to a .csproj, .fsproj or .vbproj, and any
#   TestResults/.
# - python: any __pycache__/, any virtual environment, *.egg-info/ next to a
#   pyproject.toml, setup.py or setup.cfg or in the src/ next to one, and what
#   setuptools builds in the build/ next to one.
#
# A target/, build/, bin/ or obj/ without its build file next to it may hold
# sources, and so may the rest of a Python project's build/.
set -e

src="${1:?Usage: tracked-build-output.sh <SOURCE_DIR> <LANGUAGE>}"
language="${2:?Usage: tracked-build-output.sh <SOURCE_DIR> <LANGUAGE>}"

case $language in
java) set -- ':(glob)**/target/**' ':(glob)**/build/**' ':(glob)**/.gradle/**' ;;
csharp) set -- ':(glob)**/bin/**' ':(glob)**/obj/**' ':(glob)**/TestResults/**' ;;
python) set -- ':(glob)**/__pycache__/**' ':(glob)**/*.egg-info/**' ':(glob)**/build/**' ':(glob)**/pyvenv.cfg' ;;
*)
	echo "tracked-build-output.sh: no build output known for $language" >&2
	exit 2
	;;
esac

# Whether the directory $1 holds a file that matches one of the other patterns.
has() {
	dir=$1
	shift
	for pattern in "$@"; do
		for file in "$dir"$pattern; do
			[ -f "$file" ] && return 0
		done
	done
	return 1
}

python_project() {
	has "$1" pyproject.toml setup.py setup.cfg
}

git -C "$src" -c core.quotePath=false ls-files -- "$@" |
	while IFS= read -r path; do
		prefix=
		rest=$path
		while [ "${rest#*/}" != "$rest" ]; do
			segment=${rest%%/*}
			case $language/$segment in
			java/.gradle | csharp/TestResults | python/__pycache__)
				echo "$path"
				break
				;;
			java/target)
				if has "$src/$prefix" pom.xml; then
					echo "$path"
					break
				fi
				;;
			java/build)
				if has "$src/$prefix" build.gradle build.gradle.kts; then
					echo "$path"
					break
				fi
				;;
			csharp/bin | csharp/obj)
				if has "$src/$prefix" '*.csproj' '*.fsproj' '*.vbproj'; then
					echo "$path"
					break
				fi
				;;
			python/*.egg-info)
				if python_project "$src/$prefix" || { [ "${prefix%src/}" != "$prefix" ] && python_project "$src/${prefix%src/}"; }; then
					echo "$path"
					break
				fi
				;;
			python/build)
				case ${rest#*/} in
				lib/* | lib.*/* | bdist.*/* | temp.*/*)
					if python_project "$src/$prefix"; then
						echo "$path"
						break
					fi
					;;
				esac
				;;
			python/*)
				# A test fixture can hold a pyvenv.cfg alone.
				if [ "${rest#*/}" = pyvenv.cfg ] && [ -d "$src/$prefix$segment/bin" ]; then
					echo "$path"
					break
				fi
				;;
			esac
			prefix=$prefix$segment/
			rest=${rest#*/}
		done
	done
