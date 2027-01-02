"""Record which tests the grader must see in the output for a task, in `sdk/daemon/src/evidence/<task id>.json`.

`start` writes how the task's tests name themselves, and the checksums of the files that decide which tests run.
The daemon is built with the file, so grade the task with the reference agent afterwards, at least twice, and
pass the runs' directories to `record`. It keeps the names that every run reported, which leaves a flaky test out.

    python3 tools/dataset/evidence.py start gjson-196-bf4efcb
    uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb --agent reference   # twice
    python3 tools/dataset/evidence.py record gjson-196-bf4efcb results/gjson-196-bf4efcb/none/reference/2*
    python3 tools/dataset/evidence.py check
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
DATASET = ROOT / "datasets" / "pilot"
RECORDED = ROOT / "sdk" / "daemon" / "src" / "evidence"
CHECKS = ("function_test", "intent_test")

# How the test runners of a language name a test that passed or was skipped, and the words that make them name each
# test. Rust's doc tests are left out: they are named after the code they document, which a patch may move.
DEFAULTS: dict[str, tuple[str, dict[str, str]]] = {
    "go": ("go", {"GOFLAGS": "-v"}),
    "rust": (r"^test (\S+)(?: - should panic)? \.\.\. (?:ok|ignored)", {}),
}


class EvidenceError(Exception):
    """The tests of a task cannot be recorded, or what is recorded does not fit the task."""


def checksums(task: Path) -> dict[str, str]:
    """SHA-256 of the files that decide which tests run, by the path they have below /ssebench."""
    config = yaml.safe_load((task / "sse" / "config.yaml").read_text())
    scripts, files = config.get("scripts") or {}, config.get("files") or {}
    # A task keeps its scripts next to the config; its Dockerfile copies them to scripts/.
    sources = {path: task / "sse" / Path(path).name for path in (scripts.get("build"), scripts.get("test")) if path}
    if path := files.get("future_test"):
        sources[path] = task / "sse" / path
    return {path: hashlib.sha256(source.read_bytes()).hexdigest() for path, source in sources.items()}


def load(task_id: str) -> dict[str, Any]:
    try:
        return json.loads((RECORDED / f"{task_id}.json").read_text())
    except FileNotFoundError as e:
        raise EvidenceError(f"nothing is recorded for {task_id}; run `start` first") from e


def save(task_id: str, evidence: dict[str, Any]) -> None:
    _ = (RECORDED / f"{task_id}.json").write_text(json.dumps(evidence, indent=1, ensure_ascii=False) + "\n")


def start(task_id: str, tests: str | None, env: dict[str, str]) -> None:
    task = DATASET / task_id
    language = yaml.safe_load((task / "sse" / "config.yaml").read_text())["language"]
    if tests is None:
        if language not in DEFAULTS:
            raise EvidenceError(f"{task_id} is a {language} task: say with --tests how its tests name themselves")
        tests, env = DEFAULTS[language][0], DEFAULTS[language][1] | env
    save(task_id, {"files": checksums(task), "tests": tests, **({"env": env} if env else {})})


def report_of(run: Path, check: str) -> dict[str, Any]:
    """What the daemon wrote about the tests of a graded run's check."""
    summary = json.loads((run / "summary.json").read_text())
    status = (summary.get("patch_result") or {}).get("status")
    if status != "passed":
        raise EvidenceError(f"{run}: the run did not pass ({status})")
    try:
        return json.loads((run / f"tests-{check}.json").read_text())
    except FileNotFoundError as e:
        raise EvidenceError(f"{run}: no report of {check}; was the image built after `start`?") from e


def record(task_id: str, runs: list[Path]) -> str:
    """Write the names that every run reported; returns what was recorded, in a line."""
    if len({run.resolve() for run in runs}) < 2:
        raise EvidenceError("pass at least two runs, to leave out tests that do not always pass")
    evidence = load(task_id)
    arches: set[str] = set()
    stable: dict[str, set[str]] = {}
    flaky: set[str] = set()
    for check in CHECKS:
        written = [report_of(run, check) for run in runs]
        arches |= {report["arch"] for report in written}
        reports = [set(report["reported"]) for report in written]
        stable[check] = set.intersection(*reports)
        flaky |= set.union(*reports) - stable[check]
        if not stable[check]:
            raise EvidenceError(f"{task_id}: no test was reported in {check} of every run")
    if len(arches) != 1:
        raise EvidenceError(f"{task_id}: the runs are of several architectures: {', '.join(sorted(arches))}")
    evidence["arch"] = arches.pop()
    both = set.intersection(*stable.values())
    names = {"both": both, **{check: stable[check] - both for check in CHECKS}}
    for key, value in names.items():
        evidence[key] = sorted(value)
    save(task_id, evidence)
    line = f"{task_id}: {len(both)} tests in both checks"
    line += "".join(f", {len(names[check])} only in {check}" for check in CHECKS)
    return line + (f"; not in every run: {', '.join(sorted(flaky))}" if flaky else "")


def problems() -> list[str]:
    """What is wrong with the recorded files: a task that is gone or changed, or a file without names."""
    found: list[str] = []
    for path in sorted(RECORDED.glob("*.json")):
        task, evidence = DATASET / path.stem, json.loads(path.read_text())
        if not task.is_dir():
            found.append(f"{path.stem}: no such task in {DATASET.name}")
        elif evidence["files"] != checksums(task):
            found.append(f"{path.stem}: the task changed since its tests were recorded; record them again")
        elif not evidence.get("both") or not evidence.get("arch"):
            found.append(f"{path.stem}: no names are recorded")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    begin = commands.add_parser("start", help="Write a task's file without names")
    _ = begin.add_argument("task")
    _ = begin.add_argument(
        "--tests", help="`go`, or a regular expression for a line, whose first group is the name of a test"
    )
    _ = begin.add_argument(
        "--env", action="append", default=[], metavar="NAME=WORDS", help="Words to append to a variable"
    )
    keep = commands.add_parser("record", help="Write the names that every given reference run reported")
    _ = keep.add_argument("task")
    _ = keep.add_argument("runs", type=Path, nargs="+")
    _ = commands.add_parser("check", help="Fail when a recorded file does not fit its task")
    args = parser.parse_args(argv)
    try:
        if args.command == "start":
            start(args.task, args.tests, dict(pair.split("=", 1) for pair in args.env))
        elif args.command == "record":
            print(record(args.task, args.runs))
        elif found := problems():
            raise EvidenceError("\n".join(found))
    except EvidenceError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
