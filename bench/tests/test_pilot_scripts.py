"""The `run.sh` of the C tasks: a program that never ran must not count as a fixed bug."""

import subprocess
from pathlib import Path

import pytest

PILOT = Path(__file__).parents[2] / "datasets" / "pilot"
C_TASKS = sorted(path.name for path in PILOT.glob("generic-c-*"))
QUICKJS = PILOT / "generic-c-quickjs-qjs_gh_567" / "sse" / "run.sh"


def run(script: Path, cwd: Path) -> int:
    poc = cwd / "input"
    poc.touch()
    return subprocess.run(["bash", str(script), str(poc)], cwd=cwd, capture_output=True, timeout=30).returncode


@pytest.mark.parametrize("task", C_TASKS)
def test_a_missing_program_fails(task: str, tmp_path: Path) -> None:
    assert run(PILOT / task / "sse" / "run.sh", tmp_path) != 0


@pytest.mark.parametrize(
    ("program", "status"),
    [
        ("echo fine", 0),
        ("exit 1", 0),
        ("exit 255", 0),
        ("echo 'ERROR: AddressSanitizer' >&2; exit 1", 1),
        ("kill -ABRT $$", 134),
        ("kill -KILL $$", 137),
    ],
)
def test_the_end_of_the_program_decides(program: str, status: int, tmp_path: Path) -> None:
    binary = tmp_path / "build" / "qjs"
    binary.parent.mkdir()
    _ = binary.write_text(f"#!/bin/sh\n{program}\n")
    binary.chmod(0o755)
    assert run(QUICKJS, tmp_path) == status


def test_quickjs_does_not_depend_on_what_the_project_holds(tmp_path: Path) -> None:
    (tmp_path / "a.js").mkdir()
    (tmp_path / "b.js").mkdir()
    binary = tmp_path / "build" / "qjs"
    binary.parent.mkdir()
    _ = binary.write_text('#!/bin/sh\ncat "$1" "$(dirname "$1")/a.js" && echo AddressSanitizer\n')
    binary.chmod(0o755)
    assert run(QUICKJS, tmp_path) == 1
