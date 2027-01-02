#!/usr/bin/env python3
"""Check built tool images for a task's solution outside the project's source tree.

An image fails when a file outside the source tree that the agent's user can read

- holds at least half of the distinctive lines that the reference patch or a
  hidden test adds to one file, or
- belongs to a packaged release of the project itself: a Go module, a crate, a
  Python distribution or an npm package, as a dependency of the PoC can bring in.

    uv run tools/dataset/check_images.py --image '<registry>/tool/{task}:<version>' [<task-id> ...]

It needs Docker and no network, and never pulls an image. It reads the tool
image, not the case image, because the tool layer closes /ssebench to the agent.
Text inside an archive is found only through the archive's name.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

import yaml

DATASET = Path(__file__).resolve().parents[2] / "datasets" / "pilot"
# Shorter lines, such as "return nil, err", occur everywhere.
MIN_LENGTH = 20
# Ends each section of the scan's output. Paths and source lines do not hold it.
MARK = "\x01\n"
# Runs as the agent's user: $1 is the source tree, stdin the lines to look for.
SCAN = r"""
cat > /tmp/lines
mark() { printf '\001\n'; }
outside() { find / -xdev \( -path "$1" -o -path /tmp/lines \) -prune -o -type f -readable "$2" 2>/dev/null; }
find "$1" \( -name vendor -o -name node_modules -o -name testdata \) -prune -o -type f \
    \( -name go.mod -o -name Cargo.toml -o -name pyproject.toml -o -name package.json \) -print0 |
    xargs -0r grep -HZm1 -E '^module |^name *=|^ *"name" *:'
mark
grep -rahoFf /tmp/lines "$1" | sort -u
mark
outside "$1" -print
mark
outside "$1" -print0 | xargs -0r grep -aoHZFf /tmp/lines
mark
"""


def added_lines(diff: str) -> dict[str, set[str]]:
    """The long enough lines that a diff adds, by the file it adds them to."""
    files: dict[str, set[str]] = defaultdict(set)
    name = ""
    for line in diff.split("\n"):
        if line.startswith("+++ "):
            name = line[4:].removeprefix("b/")
        elif line.startswith("+") and len(text := line[1:].strip()) >= MIN_LENGTH:
            files[name].add(text)
    return dict(files)


def release_pattern(manifest: str, line: str) -> re.Pattern[str] | None:
    """Matches the paths of a release of the package that `line` of its manifest names."""
    found = re.search(r'^module\s+"?([^\s"]+)|["\']([^"\']+)["\'],?\s*(?:#.*)?$', line.strip())
    if not found:
        return None
    name = found[1] or found[2]
    match Path(manifest).name:
        case "go.mod":
            # The module cache writes an upper-case letter as "!" and its lower case.
            base = re.sub(r"[A-Z]", lambda m: "!" + m[0].lower(), re.sub(r"[./]v\d+$", "", name))
            return re.compile(rf"/pkg/mod/(cache/download/)?{re.escape(base)}([./]v\d+)?(@[^/]+|/@v/[^/]+\.zip$)")
        case "Cargo.toml":
            return re.compile(rf"/registry/(src|cache)/[^/]+/{re.escape(name)}-\d[^/]*")
        case "pyproject.toml":
            loose = "[-_.]+".join(map(re.escape, re.split(r"[-_.]+", name)))
            return re.compile(rf"/{loose}-\d[^/]*\.(dist-info(?=/METADATA$)|whl$|tar\.gz$)", re.IGNORECASE)
        case _:
            return re.compile(rf"/node_modules/{re.escape(name)}(?=/package\.json$)")


def releases(manifests: Iterable[tuple[str, str]], paths: Iterable[str]) -> list[str]:
    """The releases of the packages in `manifests` that `paths` belong to."""
    known = set(paths)
    patterns = {p for m in manifests if (p := release_pattern(*m))}
    found = {path[: m.end()] for path in known for p in patterns if (m := p.search(path))}
    # pip writes direct_url.json when it installs a local tree, which is the task's own.
    return sorted(f for f in found if f"{f}/direct_url.json" not in known)


def copies(diff: dict[str, set[str]], in_tree: set[str], hits: dict[str, set[str]]) -> list[str]:
    """The files in `hits` that hold half of what `diff` adds to a file and the tree lacks."""

    def held(lines: set[str], found: set[str]) -> set[str]:
        # grep -o prints only the longest of several lines that match in one place.
        return {line for line in lines if any(line in f for f in found)}

    wanted = {name: lines - held(lines, in_tree) for name, lines in diff.items()}
    # One or two lines of a longer diff can be in an unrelated file by chance.
    least = min(3, sum(map(len, wanted.values())))
    return [
        f"{path} holds {n} of {len(lines)} lines of {name}"
        for path, found in sorted(hits.items())
        for name, lines in wanted.items()
        if lines and (n := len(held(lines, found))) >= max(least, len(lines) / 2)
    ]


def pairs(section: str) -> list[tuple[str, str]]:
    """The (file, line) pairs in the output of grep -HZ."""
    return [(path, text) for line in section.split("\n") for path, _, text in [line.partition("\0")]]


def check(task: Path, image: str) -> list[str]:
    config = yaml.safe_load((task / "sse/config.yaml").read_text())
    files = config["files"]
    diffs = [
        added_lines((task / "sse" / files[key]).read_text(errors="surrogateescape"))
        for key in ("patch", "future_test")
        if files.get(key)
    ]
    lines = sorted({line for diff in diffs for added in diff.values() for line in added})
    docker = ["docker", "run", "--rm", "-i", "--pull", "never", "--network", "none", "--cap-drop", "ALL", "--cpus", "2"]
    scan = subprocess.run(
        [
            *docker,
            "--user",
            "1000:1000",
            "-e",
            "LC_ALL=C",
            "--entrypoint",
            "sh",
            image,
            "-c",
            SCAN,
            "scan",
            config["source"],
        ],
        input="".join(f"{line}\n" for line in lines).encode(errors="surrogateescape"),
        capture_output=True,
    )
    sections = scan.stdout.decode(errors="surrogateescape").split(MARK)
    if len(sections) != 5 or not sections[2]:
        raise RuntimeError(f"cannot scan {image}: {scan.stderr.decode(errors='replace').strip()}")
    hits: dict[str, set[str]] = defaultdict(set)
    for path, text in pairs(sections[3]):
        hits[path].add(text)
    found = [
        f"{release} is a release of the project" for release in releases(pairs(sections[0]), sections[2].split("\n"))
    ]
    return found + [copy for diff in diffs for copy in copies(diff, set(sections[1].split("\n")), hits)]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("tasks", nargs="*", metavar="TASK", help="tasks to check (default: every task)")
    parser.add_argument("--dir", type=Path, default=DATASET, help="dataset directory (default: datasets/pilot)")
    parser.add_argument("--image", required=True, help="tool image; {task} stands for the task ID in lower case")
    args = parser.parse_args()
    status = 0
    for name in args.tasks or sorted(p.parents[1].name for p in args.dir.glob("*/sse/config.yaml")):
        try:
            found = check(args.dir / name, args.image.format(task=name.lower()))
        except (OSError, RuntimeError) as e:
            print(f"ERROR {name}: {e}", file=sys.stderr)
            status = 2
            continue
        print(f"{'FAIL' if found else 'ok'} {name}", *found, sep="\n  ")
        status = status or int(bool(found))
    return status


if __name__ == "__main__":
    sys.exit(main())
