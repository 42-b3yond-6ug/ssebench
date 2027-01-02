"""The `just run-all` recipe, run as the Bash script it is, with a stand-in for `uv`."""

import os
import shutil
import signal
import subprocess
import textwrap
from pathlib import Path

import pytest

CHECKOUT = Path(__file__).parents[2]
# A Nix build has no /usr/bin/env.
BASH = shutil.which("bash") or "bash"

# Lists two tasks. A run notes its task and ends as $OUTCOMES says for it: a grade, or an exit status.
GRADING_UV = (
    f"#!{BASH}\n"
    + """\
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\nthird\\n%b' "${MORE:-}" ;;
    "run ssebench run"*)
        echo "$7" >> "$RUNS"
        read -ra outcomes <<<"$OUTCOMES"
        outcome=${outcomes[$(wc -l < "$RUNS") - 1]}
        case "$outcome" in
            [0-9]) exit "$outcome" ;;
            skipped) echo "Skipped: already graded passed with the same settings in results" ;;
            skipped-failed) echo "Skipped: already graded failed with the same settings in results"; exit 1 ;;
            not-pass) echo "Skipped: 3 tests"; echo "Grade: failed (why)"; exit 1 ;;
            noisy-*) echo "Skipped: already graded passed"; echo "Grade: ${outcome#noisy-} (why)" ;;
            *) echo "Grade: agent output"; echo "Grade: $outcome (why)" ;;
        esac
        ;;
esac
"""
)

# Lists two tasks. A run notes its task, then gets Ctrl+C with the whole process group and, like
# `ssebench run`, still ends with status 0.
UV = (
    f"#!{BASH}\n"
    + """\
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\n' ;;
    "run ssebench run"*)
        echo "$7" >> "$RUNS"
        trap 'exit 0' INT
        kill -INT 0
        ;;
esac
"""
)


def recipe() -> str:
    """The body of the recipe: the indented lines after its name."""
    lines = (CHECKOUT / "just" / "bench.just").read_text().split("\nrun-all *args:\n")[1].splitlines()
    end = next(i for i, line in enumerate(lines) if line and not line.startswith(" "))
    return textwrap.dedent("\n".join(lines[:end]))


def run_all(
    tmp_path: Path, uv_script: str, *options: str, **env: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """The recipe's result with `uv_script` as `uv`, and the tasks it ran."""
    script, uv, runs = tmp_path / "run-all", tmp_path / "uv", tmp_path / "runs"
    _ = script.write_text(recipe())
    _ = uv.write_text(uv_script)
    uv.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--agent", "reference", *options],
        cwd=CHECKOUT,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNS": str(runs), **env},
        capture_output=True,
        text=True,
        timeout=30,
        start_new_session=True,
        # A shell's background job starts with Ctrl+C ignored, and its children inherit that.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    return result, runs.read_text().split()


def test_ctrl_c_stops_the_remaining_tasks(tmp_path: Path) -> None:
    result, ran = run_all(tmp_path, UV)

    assert ran == ["first"], result.stderr
    assert result.returncode == 130


@pytest.mark.parametrize(
    ("outcomes", "status", "count", "invalid"),
    [
        ("passed failed passed", 0, "Ran 3 tasks: 2 passed, 1 failed", None),
        ("passed error failed", 1, "Ran 3 tasks: 1 passed, 1 failed, 1 error", "second"),
        ("1 passed error", 1, "Ran 3 tasks: 1 passed, 1 error, 1 not recorded", "first third"),
    ],
)
def test_the_end_counts_the_grades_and_names_the_runs_without_a_valid_one(
    tmp_path: Path, outcomes: str, status: int, count: str, invalid: str | None
) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, OUTCOMES=outcomes)

    assert ran == ["first", "second", "third"]
    assert result.returncode == status
    assert result.stdout.splitlines()[-1] == count
    assert (f"No valid result: {invalid}\n" in result.stderr) is (invalid is not None)


MORE = "fourth\\nfifth\\n"


def test_three_runs_in_a_row_without_a_valid_result_stop_the_rest(tmp_path: Path) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, OUTCOMES="error skipped 1 error passed", MORE=MORE)

    assert ran == ["first", "second", "third", "fourth"]
    assert result.returncode == 1
    assert "1 tasks are not run" in result.stderr and "--skip-graded" in result.stderr
    assert result.stdout.splitlines()[-2:] == [
        "Skipped 1 tasks that already have a grade",
        "Ran 3 tasks: 2 error, 1 not recorded",
    ]


@pytest.mark.parametrize(
    ("options", "outcomes"),
    [
        ((), "error error failed error error"),
        (("--keep-going",), "error error error error passed"),
        # --require-pass ends a run that was graded failed with status 1.
        (("--require-pass",), "not-pass not-pass not-pass not-pass passed"),
    ],
)
def test_the_batch_goes_on(tmp_path: Path, options: tuple[str, ...], outcomes: str) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, *options, OUTCOMES=outcomes, MORE=MORE)

    assert len(ran) == 5
    assert "Ran 5 tasks" in result.stdout and "not run" not in result.stderr


def test_a_batch_whose_tasks_are_all_graded_runs_nothing(tmp_path: Path) -> None:
    result, _ = run_all(tmp_path, GRADING_UV, "--skip-graded", OUTCOMES="skipped skipped skipped")

    assert result.returncode == 0
    assert result.stdout.splitlines()[-2:] == ["Skipped 3 tasks that already have a grade", "Ran 0 tasks"]


def test_what_a_run_prints_cannot_hide_its_grade(tmp_path: Path) -> None:
    result, _ = run_all(tmp_path, GRADING_UV, OUTCOMES="noisy-error noisy-failed noisy-passed")

    assert result.returncode == 1
    assert result.stdout.splitlines()[-1] == "Ran 3 tasks: 1 passed, 1 failed, 1 error"
    assert "No valid result: first\n" in result.stderr


def test_skipped_tasks_that_did_not_pass_keep_the_exit_status_of_require_pass(tmp_path: Path) -> None:
    result, ran = run_all(
        tmp_path,
        GRADING_UV,
        "--require-pass",
        OUTCOMES="skipped-failed skipped-failed skipped-failed passed",
        MORE="fourth\\n",
    )

    assert ran == ["first", "second", "third", "fourth"]
    assert result.returncode == 1
    assert result.stdout.splitlines()[-2:] == ["Skipped 3 tasks that already have a grade", "Ran 1 tasks: 1 passed"]
