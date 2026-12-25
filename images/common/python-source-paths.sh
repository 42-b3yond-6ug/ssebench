#!/bin/sh
# python-source-paths.sh <SOURCE_DIR> [ROOT]: list the files below ROOT (/ by
# default) through which a Python interpreter imports from SOURCE_DIR: the .pth
# files, .egg-link files and import hooks that an editable install (pip install
# -e, uv sync) writes into a site-packages directory. A copy elsewhere, such as
# in uv's cache, imports nothing. Only literal paths are found.
set -e

[ -n "${1:-}" ] || {
	echo "Usage: python-source-paths.sh <SOURCE_DIR> [ROOT]" >&2
	exit 2
}
# The install may have seen another form of the path than the argument: with
# links resolved, or without.
source=$(realpath -s -m -- "$1")
physical=$(realpath -m -- "$1")
root=${2:-/}

# The directory as a whole path, or a path in it: /src/app2 and /opt/src/app
# are other directories than /src/app.
named() {
	escaped=$(printf '%s\n' "$1" | sed 's/[][\.*^$+?(){}|]/\\&/g')
	printf '(^|[^[:alnum:]_./-])(/|file://)?%s([^[:alnum:]_.@-]|$)\n' "$escaped"
}

# setuptools names its hook __editable___<name>_finder.py, meson-python
# _<name>_editable_loader.py, and scikit-build-core _<name>_editable.py.
find "$root" -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /ssebench-repo \) -prune -o \
	-type f \( -path '*/site-packages/*' -o -path '*/dist-packages/*' \) \
	\( -name '*.pth' -o -name '*.egg-link' -o -name '__editable__*.py' -o -name '_*_editable*.py' \) \
	-exec grep -lE -e "$(named "$source")" -e "$(named "$physical")" -- {} + | sort
