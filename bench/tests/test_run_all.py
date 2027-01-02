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

# Lists three tasks. A run notes its task and ends as $OUTCOMES says for it: a grade, or an exit status.
GRADING_UV = (
    f"#!{BASH}\n"
    + """\
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\nthird\\n%b' "${MORE:-}" ;;
    "run ssebench run"*)
        echo "$7" >> "$RUNS"
        read -ra outcomes <<<"$OUTCOMES"
        tasks=(first second third fourth fifth)
        for i in "${!tasks[@]}"; do if [ "${tasks[i]}" = "$7" ]; then outcome=${outcomes[i]}; fi; done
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

# Lists four tasks. A run ends once as many runs as $TOGETHER are in progress, or after a second, and notes how
# many it saw.
PARALLEL_UV = (
    f"#!{BASH}\n"
    + """\
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\nthird\\nfourth\\n' ;;
    "run ssebench run"*)
        echo "$7" >> "$RUNS"
        : > "$RUNS.$7"
        most=0
        for _ in {1..20}; do
            now=("$RUNS".*)
            if [ ${#now[@]} -gt "$most" ]; then most=${#now[@]}; fi
            if [ "$most" -ge "$TOGETHER" ]; then break; fi
            sleep 0.05
        done
        sleep 0.2
        echo "Seen: $most"
        echo "a line of $7's log" >&2
        rm "$RUNS.$7"
        echo "Grade: passed (why)"
        ;;
esac
"""
)

# Lists four tasks. Once two runs are in progress, $SIGNAL reaches the whole process group. Like `ssebench run`, each
# run then takes a moment to record its results and ends with status 0.
INTERRUPTED_UV = (
    f"#!{BASH}\n"
    + """\
case "$*" in
    "run ssebench tasks list"*) printf 'TASK\\nfirst\\nsecond\\nthird\\nfourth\\n' ;;
    "run ssebench run"*)
        trap 'sleep 0.3; echo "$7" >> "$RUNS.recorded"; echo "Recorded $7"; exit 0' INT TERM
        echo "$7" >> "$RUNS"
        while [ "$(wc -l < "$RUNS")" -lt 2 ]; do sleep 0.05; done
        if [ "$7" = second ]; then kill -"$SIGNAL" 0; fi
        for _ in {1..100}; do sleep 0.05; done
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
    out, err = tmp_path / "out", tmp_path / "err"
    _ = script.write_text(recipe())
    _ = uv.write_text(uv_script)
    uv.chmod(0o755)
    # Files instead of pipes: a pipe would also wait for a run that the recipe left behind.
    with out.open("w") as stdout, err.open("w") as stderr:
        status = subprocess.run(
            ["bash", str(script), "--agent", "reference", *options],
            cwd=CHECKOUT,
            env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNS": str(runs), **env},
            stdout=stdout,
            stderr=stderr,
            timeout=30,
            start_new_session=True,
            # A shell's background job starts with Ctrl+C ignored, and its children inherit that.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        ).returncode
    result = subprocess.CompletedProcess(options, status, out.read_text(), err.read_text())
    return result, runs.read_text().split() if runs.exists() else []


def test_ctrl_c_stops_the_remaining_tasks(tmp_path: Path) -> None:
    result, ran = run_all(tmp_path, UV)

    assert ran == ["first"], result.stderr
    assert result.returncode == 130


@pytest.mark.parametrize("sent", ["INT", "TERM"])
def test_a_signal_waits_until_every_run_has_recorded_its_results(tmp_path: Path, sent: str) -> None:
    result, ran = run_all(tmp_path, INTERRUPTED_UV, "--jobs", "2", SIGNAL=sent)

    recorded = tmp_path / "runs.recorded"
    assert recorded.exists() and sorted(recorded.read_text().split()) == ["first", "second"], result.stderr
    assert sorted(ran) == ["first", "second"]
    assert result.returncode == 130
    assert "the remaining tasks are not run" in result.stderr
    # What a run prints after the signal still shows.
    assert "[first] Recorded first\n" in result.stdout and "[second] Recorded second\n" in result.stdout


@pytest.mark.parametrize("options", [("--jobs", "3"), ("--jobs=3",), ()])
def test_jobs_limits_how_many_tasks_run_at_the_same_time(tmp_path: Path, options: tuple[str, ...]) -> None:
    together = 3 if options else 1
    # Each run waits for one more than it may see.
    result, ran = run_all(tmp_path, PARALLEL_UV, *options, TOGETHER=str(together + 1))

    assert sorted(ran) == ["first", "fourth", "second", "third"]
    assert result.returncode == 0
    seen = [int(line.rsplit(" ", 1)[1]) for line in result.stdout.splitlines() if "Seen: " in line]
    assert len(seen) == 4 and max(seen) == together
    assert result.stdout.splitlines()[-1] == "Ran 4 tasks: 4 passed"


def test_with_several_jobs_each_line_names_its_task(tmp_path: Path) -> None:
    result, _ = run_all(tmp_path, PARALLEL_UV, "--jobs", "2", TOGETHER="2")

    lines = result.stdout.splitlines()
    for task in ("first", "second", "third", "fourth"):
        begin, *output, end = [line for line in lines if task in line]
        assert (begin, end) == (f">>> {task}", f"<<< {task}: passed")
        assert sorted(output) == [
            f"[{task}] Grade: passed (why)",
            f"[{task}] Seen: 2",
            f"[{task}] a line of {task}'s log",
        ]


@pytest.mark.parametrize("options", [("--jobs",), ("--jobs", "0"), ("--jobs", "all"), ("--jobs=",)])
def test_jobs_takes_a_number_of_at_least_1(tmp_path: Path, options: tuple[str, ...]) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, *options, OUTCOMES="passed passed passed")

    assert result.returncode == 2 and not ran
    assert "--jobs takes a number of at least 1" in result.stderr


@pytest.mark.parametrize("jobs", ["1", "3"])
@pytest.mark.parametrize(
    ("outcomes", "status", "count", "invalid"),
    [
        ("passed failed passed", 0, "Ran 3 tasks: 2 passed, 1 failed", None),
        ("passed error failed", 1, "Ran 3 tasks: 1 passed, 1 failed, 1 error", "second"),
        ("1 passed error", 1, "Ran 3 tasks: 1 passed, 1 error, 1 not recorded", "first third"),
    ],
)
def test_the_end_counts_the_grades_and_names_the_runs_without_a_valid_one(
    tmp_path: Path, outcomes: str, status: int, count: str, invalid: str | None, jobs: str
) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, "--jobs", jobs, OUTCOMES=outcomes)

    assert sorted(ran) == ["first", "second", "third"]
    assert result.returncode == status
    assert result.stdout.splitlines()[-1] == count
    named = [line.split(": ")[1].split() for line in result.stderr.splitlines() if line.startswith("No valid result")]
    # With several jobs, in the order in which the runs ended.
    assert [sorted(tasks) for tasks in named] == ([invalid.split()] if invalid else [])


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


def test_with_several_jobs_the_runs_in_progress_still_count_when_the_rest_is_stopped(tmp_path: Path) -> None:
    more = "fourth\\nfifth\\nsixth\\nseventh\\neighth\\nninth\\n"
    result, ran = run_all(tmp_path, GRADING_UV, "--jobs", "2", OUTCOMES="error error 1 error error", MORE=more)

    # The third invalid run ends while at most one other is in progress.
    assert len(ran) in (3, 4)
    assert result.returncode == 1
    assert f"{9 - len(ran)} tasks are not run" in result.stderr
    assert f"Ran {len(ran)} tasks: " in result.stdout.splitlines()[-1]


@pytest.mark.parametrize(
    ("options", "outcomes"),
    [
        ((), "error error failed error error"),
        (("--keep-going",), "error error error error passed"),
        (("--keep-going", "--jobs", "2"), "error error error error passed"),
        # --require-pass ends a run that was graded failed with status 1.
        (("--require-pass",), "not-pass not-pass not-pass not-pass passed"),
    ],
)
def test_the_batch_goes_on(tmp_path: Path, options: tuple[str, ...], outcomes: str) -> None:
    result, ran = run_all(tmp_path, GRADING_UV, *options, OUTCOMES=outcomes, MORE=MORE)

    assert len(ran) == 5
    assert "Ran 5 tasks" in result.stdout and "not run" not in result.stderr


@pytest.mark.parametrize("jobs", ["1", "3"])
def test_a_batch_whose_tasks_are_all_graded_runs_nothing(tmp_path: Path, jobs: str) -> None:
    result, _ = run_all(tmp_path, GRADING_UV, "--skip-graded", "--jobs", jobs, OUTCOMES="skipped skipped skipped")

    assert result.returncode == 0
    assert result.stdout.splitlines()[-2:] == ["Skipped 3 tasks that already have a grade", "Ran 0 tasks"]


def test_what_a_run_prints_cannot_hide_its_grade(tmp_path: Path) -> None:
    result, _ = run_all(tmp_path, GRADING_UV, OUTCOMES="noisy-error noisy-failed noisy-passed")

    assert result.returncode == 1
    assert result.stdout.splitlines()[-1] == "Ran 3 tasks: 1 passed, 1 failed, 1 error"
    assert "No valid result: first\n" in result.stderr


@pytest.mark.parametrize("jobs", ["1", "3"])
def test_skipped_tasks_that_did_not_pass_keep_the_exit_status_of_require_pass(tmp_path: Path, jobs: str) -> None:
    result, ran = run_all(
        tmp_path,
        GRADING_UV,
        "--require-pass",
        "--jobs",
        jobs,
        OUTCOMES="skipped-failed skipped-failed skipped-failed passed",
        MORE="fourth\\n",
    )

    assert sorted(ran) == ["first", "fourth", "second", "third"]
    assert result.returncode == 1
    assert result.stdout.splitlines()[-2:] == ["Skipped 3 tasks that already have a grade", "Ran 1 tasks: 1 passed"]
