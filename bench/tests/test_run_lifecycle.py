"""`ssebench run --run-id`, and what a run does when the CLI is asked to stop."""

import argparse
import json
import os
import re
import shutil
import signal
import stat
import sys
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sse.verdict import GradeStatus

from ssebench import stack
from ssebench.agents import Agent
from ssebench.backends import RUN_ID_LABEL, DockerBackend, Images, RunHandle
from ssebench.cli import cli
from ssebench.errors import UserError
from ssebench.models import NoModel
from ssebench.runner import BenchmarkSandboxRunner, RunOutcome
from ssebench.runner.lifecycle import RunGuard, check_run_id, execute
from ssebench.runner.result import PatchResult, PerTaskEvaluationResult, RuntimeResult
from ssebench.tasks import LocalTask

from .conftest import FakeDocker, finished_run

TASK = "demo-1"


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK)
    return LocalTask(TASK, dataset)


def sandbox_runner(task: LocalTask, run_id: str | None = None) -> BenchmarkSandboxRunner:
    runner = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name=task.name), task, 60, 2, run_id=run_id)
    runner.images = Images(agent="registry.test/agent-image")
    return runner


def command(runner: BenchmarkSandboxRunner, results: Path) -> list[str]:
    return DockerBackend().run_command(runner.run_spec(results, None))


def labels(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == "--label"]


@pytest.mark.parametrize("run_id", ["a", "3f2c9d1e-7b3a-4c1e-9a55-0d3e6b7c1a22", "run_1.beta-2", "A" * 64])
def test_run_ids_that_label_values_accept(run_id: str) -> None:
    assert check_run_id(run_id) == run_id


@pytest.mark.parametrize(
    "run_id", ["", "-x", ".x", "a b", "a=b", "a,b", "a/b", "$(id)", "a\nb", "A" * 65, "é", "latest", "Latest", "LATEST"]
)
def test_other_run_ids_are_rejected(run_id: str) -> None:
    with pytest.raises(ValueError):
        _ = check_run_id(run_id)
    with pytest.raises(SystemExit) as exit_info:
        _ = cli.build_parser()[0].parse_args(["run", "--agent", "dummy", "--task", TASK, "--run-id", run_id])
    assert exit_info.value.code == 2


def test_a_run_without_an_id_gets_a_generated_one(task: LocalTask, tmp_path: Path) -> None:
    first, second = sandbox_runner(task), sandbox_runner(task)

    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", first.run_id)
    assert first.run_id != second.run_id
    assert f"{RUN_ID_LABEL}={first.run_id}" in labels(command(first, tmp_path))


def run_args(**overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "model": None,
        "agent": "reference",
        "task": TASK,
        "local": "",
        "catalog": "",
        "mode": "sandbox",
        "tool_layer": None,
        "timeout": 60,
        "difficulty": 2,
        "keep_container": False,
        "egress": "restricted",
        "run_id": None,
    }
    return argparse.Namespace(**(defaults | overrides))


def test_run_passes_the_run_id_to_the_runner(task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runners: list[BenchmarkSandboxRunner] = []
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: runners.append(self))
    monkeypatch.setattr(BenchmarkSandboxRunner, "run", finished_run)

    assert cli.cmd_run(run_args(local=str(tmp_path / "pilot"), run_id="from-the-ui")) == 0

    [runner] = runners
    assert runner.run_id == "from-the-ui"


def test_run_refuses_an_id_that_has_results_before_it_starts_anything(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)
    taken = tmp_path / "results" / TASK / "none" / "reference" / "again"
    taken.mkdir(parents=True)

    def fail() -> None:
        raise AssertionError("the proxy must not start")

    monkeypatch.setattr(stack, "up", fail)

    assert cli.cmd_run(run_args(local=str(tmp_path / "pilot"), run_id="again")) == 1
    assert "already has results" in caplog.text
    assert list(taken.iterdir()) == []


class Started(list[BenchmarkSandboxRunner]):
    """The runs that `ssebench run` started, each of which got the `grade` of that moment."""

    grade: GradeStatus = "passed"


@pytest.fixture
def started(task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Started:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    runs = Started()

    def run(runner: BenchmarkSandboxRunner) -> RunOutcome:
        runs.append(runner)
        directory = Path("results") / TASK / "none" / "reference" / runner.run_id
        directory.mkdir(parents=True)
        summary = PerTaskEvaluationResult(
            task=task.get_task_metadata(),
            config=runner._run_config(),
            patch_result=PatchResult(
                status=runs.grade, build_success=True, pov_passed=0, pov_total=1, func_test_success=True
            ),
            runtime_result=RuntimeResult(agent_duration=0, agent_timeout=False, evaluator_timeout=False),
            spend=0,
            run_id=runner.run_id,
            started_at=datetime(2027, 1, 1, 12, len(runs), tzinfo=UTC),
            task_files_sha256=runner.task.files_sha256(),
            dataset_version=runner.task.dataset_version(),
        )
        _ = (directory / "summary.json").write_text(summary.model_dump_json())
        return RunOutcome(directory, summary)

    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "run", run)
    return runs


@pytest.mark.parametrize(
    ("earlier", "changed", "skipped"),
    [
        (["passed"], {}, True),
        (["failed"], {}, True),
        (["error"], {}, False),
        (["error", "failed"], {}, True),
        # The report counts the latest run.
        (["failed", "error"], {}, False),
        (["passed"], {"timeout": 61}, False),
        (["passed"], {"egress": "open"}, False),
        (["passed"], {"hint_level": 0}, False),
    ],
)
def test_skip_graded_runs_nothing_if_the_run_in_the_report_has_a_grade_and_the_same_settings(
    earlier: list[GradeStatus],
    changed: dict[str, int | str],
    skipped: bool,
    started: Started,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    options: dict[str, Any] = {"local": str(tmp_path / "pilot"), "timeout": 60}
    for grade in earlier:
        started.grade = grade
        assert cli.cmd_run(run_args(**options)) == 0
    _ = capsys.readouterr()

    assert cli.cmd_run(run_args(**(options | {"skip_graded": True} | changed))) == 0

    assert len(started) == len(earlier) + (not skipped)
    assert (f"Skipped: already graded {earlier[-1]}" in capsys.readouterr().out) is skipped


def test_skip_graded_runs_a_task_whose_files_changed(started: Started, tmp_path: Path) -> None:
    options: dict[str, Any] = {"local": str(tmp_path / "pilot"), "skip_graded": True}
    assert cli.cmd_run(run_args(**options)) == 0
    script = tmp_path / "pilot" / TASK / "sse" / "test.sh"
    _ = script.write_text("#!/bin/sh\nexit 1\n")

    assert cli.cmd_run(run_args(**options)) == 0
    assert cli.cmd_run(run_args(**options)) == 0

    assert len(started) == 2


def test_skip_graded_runs_a_task_of_a_new_dataset_version(started: Started, tmp_path: Path) -> None:
    options: dict[str, Any] = {"local": str(tmp_path / "pilot"), "skip_graded": True}
    assert cli.cmd_run(run_args(**options)) == 0
    _ = (tmp_path / "pilot" / "dataset.yaml").write_text("version: demo-v2\n")

    assert cli.cmd_run(run_args(**options)) == 0
    assert cli.cmd_run(run_args(**options)) == 0

    assert len(started) == 2


def test_skip_graded_ignores_a_damaged_summary_and_keeps_the_exit_status(started: Started, tmp_path: Path) -> None:
    started.grade = "failed"
    options: dict[str, Any] = {"local": str(tmp_path / "pilot"), "skip_graded": True}
    assert cli.cmd_run(run_args(**options)) == 0
    damaged = tmp_path / "results" / TASK / "none" / "reference" / "r-damaged"
    damaged.mkdir()
    _ = (damaged / "summary.json").write_bytes(b"\xff\xfe")

    assert cli.cmd_run(run_args(**options)) == 0
    assert cli.cmd_run(run_args(**options, require_pass=True)) == 1

    assert len(started) == 1


def test_run_refuses_a_full_disk_before_it_starts_anything(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    def fail() -> None:
        raise AssertionError("the proxy must not start")

    monkeypatch.setattr(stack, "up", fail)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(total=10**12, free=10**6))

    with pytest.raises(UserError, match="Only 0 MiB are free"):
        _ = cli.cmd_run(run_args(local=str(tmp_path / "pilot")))

    assert not (tmp_path / "results").exists()


# A stand-in for `docker` that runs a "container" until it is stopped: `run` writes the --cidfile and
# waits, `stop` ends the waiting `run` the way a real stop makes the entrypoint exit with 1.
FAKE_DOCKER = """#!/bin/sh
echo "$@" >> "$FAKE_DOCKER_LOG"
case "$1" in
run)
    shift
    while [ $# -gt 0 ]; do
        if [ "$1" = --cidfile ]; then echo container-1 > "$2"; fi
        shift
    done
    echo $$ > "$FAKE_DOCKER_PID"
    trap 'exit 1' TERM
    i=0
    while [ $i -lt 1200 ]; do sleep 0.05; i=$((i+1)); done  # ends a run that nothing stops
    ;;
stop)
    kill -TERM "$(cat "$FAKE_DOCKER_PID")"
    ;;
esac
"""


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    _ = docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker.log"
    _ = log.write_text("")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    monkeypatch.setenv("FAKE_DOCKER_PID", str(tmp_path / "docker.pid"))
    monkeypatch.chdir(tmp_path)
    return log


def signal_when_started(tmp_path: Path, signum: signal.Signals, times: int = 1) -> threading.Thread:
    """Send this process `signum` once the fake container is running, and nothing if it never runs."""

    def send() -> None:
        pid_file = tmp_path / "docker.pid"
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text().strip()):
            if time.monotonic() > deadline:
                return  # no guard may be listening, and the signal would end the test run
            time.sleep(0.025)
        for _ in range(times):
            os.kill(os.getpid(), signum)
            threading.Event().wait(0.05)  # so that they arrive as separate signals

    thread = threading.Thread(target=send)
    thread.start()
    return thread


@pytest.mark.parametrize(
    ("signum", "times"),
    [(signal.SIGINT, 1), (signal.SIGTERM, 1), (signal.SIGTERM, 3), (signal.SIGHUP, 1), (signal.SIGHUP, 3)],
)
def test_a_signal_stops_the_container_and_the_summary_is_still_written(
    signum: signal.Signals,
    times: int,
    task: LocalTask,
    tmp_path: Path,
    fake_docker: Path,
) -> None:
    # A signal that the guard does not take ends the test, not the whole test run.
    def unguarded(signum: int, _frame: object) -> None:
        raise AssertionError(f"{signal.Signals(signum).name} ended the run")

    before = {sig: signal.signal(sig, unguarded) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)}
    runner = sandbox_runner(task, "stopped")
    thread = signal_when_started(tmp_path, signum, times)

    try:
        with RunGuard():
            runner.run()
            thread.join()
    finally:
        thread.join()
        for sig, handler in before.items():
            _ = signal.signal(sig, handler)

    assert "stop --time 20 container-1" in fake_docker.read_text().splitlines()
    summary = json.loads((tmp_path / "results" / TASK / "none" / "dummy" / "stopped" / "summary.json").read_text())
    assert summary["run_id"] == "stopped"
    assert summary["config"]["agent"] == "dummy"
    assert summary["patch_result"]["error_msg"] == "No result: evaluator did not produce output"
    assert summary["spend"] == 0


def test_a_second_ctrl_c_ends_the_process_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "isatty", lambda fd: True)
    # A shell starts a background job with Ctrl-C ignored, and the guard goes back to what it found.
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with RunGuard(), pytest.raises(KeyboardInterrupt):
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(0.3)
            os.kill(os.getpid(), signal.SIGINT)
    finally:
        _ = signal.signal(signal.SIGINT, before)


@pytest.mark.parametrize(("terminal", "gap"), [(True, 0), (False, 0), (False, 0.3)])
def test_one_ctrl_c_that_arrives_twice_counts_once(monkeypatch: pytest.MonkeyPatch, terminal: bool, gap: float) -> None:
    monkeypatch.setattr(os, "isatty", lambda fd: terminal)
    with RunGuard() as guard:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(gap)
        os.kill(os.getpid(), signal.SIGINT)
        assert guard.signalled


def test_a_copy_of_the_signal_counts_as_one_after_a_slow_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RunGuard, "REPEAT_SECONDS", 0.2)

    def ended(_signum: int, _frame: object) -> None:
        raise AssertionError("the copy ended the run")

    def slow_stop(*_: object) -> None:
        time.sleep(0.4)

    monkeypatch.setattr(DockerBackend, "stop", slow_stop)
    before = signal.signal(signal.SIGTERM, ended)
    try:
        with RunGuard() as guard:
            guard.attach(DockerBackend(), RunHandle(run_id="r"))
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGTERM)
            assert guard.signalled
    finally:
        _ = signal.signal(signal.SIGTERM, before)


def test_another_signal_ends_the_process_after_the_first_second(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(RunGuard, "REPEAT_SECONDS", 0)

    def ended(_signum: int, _frame: object) -> None:
        raise InterruptedError

    before = signal.signal(signal.SIGTERM, ended)
    try:
        with RunGuard(), pytest.raises(InterruptedError):
            os.kill(os.getpid(), signal.SIGTERM)
            os.kill(os.getpid(), signal.SIGTERM)
    finally:
        _ = signal.signal(signal.SIGTERM, before)


@pytest.mark.parametrize("nohup", [True, False])
def test_a_closed_terminal_reaches_docker_run_except_under_nohup(
    nohup: bool, task: LocalTask, tmp_path: Path, fake_docker: Path
) -> None:
    groups: list[int] = []
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)

    def hang_up_then_stop() -> None:
        signal_when_started(tmp_path, signal.SIGHUP, times=0).join()
        pid = int((tmp_path / "docker.pid").read_text())
        groups.append(os.getpgid(pid))
        os.kill(os.getpid(), signal.SIGHUP)
        if nohup:
            os.kill(pid, signal.SIGTERM)

    thread = threading.Thread(target=hang_up_then_stop)
    thread.start()
    try:
        with RunGuard() as guard:
            sandbox_runner(task, "hung-up").run()
            thread.join()
            assert guard.signalled is not nohup
    finally:
        thread.join()
        _ = signal.signal(signal.SIGHUP, before)
    assert (groups != [os.getpgrp()]) is nohup


@pytest.mark.parametrize("open_output", [os.openpty, os.pipe])
def test_a_terminal_that_is_gone_does_not_break_the_end_of_the_run(
    open_output: Callable[[], tuple[int, int]], task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "run", finished_run)
    reader, stdout = open_output()
    os.close(reader)

    with open(stdout, "w") as gone:
        monkeypatch.setattr(sys, "stdout", gone)
        assert cli.cmd_run(run_args(local=str(tmp_path / "pilot"))) == 0


def test_the_handlers_are_restored_when_the_guard_ends(fake_docker: Path) -> None:
    before = {sig: signal.getsignal(sig) for sig in RunGuard.SIGNALS}

    with RunGuard():
        assert signal.getsignal(signal.SIGTERM) != before[signal.SIGTERM]

    assert {sig: signal.getsignal(sig) for sig in RunGuard.SIGNALS} == before


def sandbox_spec(task: LocalTask, tmp_path: Path):
    return sandbox_runner(task, "spec").run_spec(tmp_path, None)


def test_a_container_that_finishes_on_its_own_is_left_alone(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    # The backend is watched, not the commands: the fake writes no container ID, so a stop would run none.
    stopped: list[object] = []
    monkeypatch.setattr(DockerBackend, "stop", lambda *args: stopped.append(args))

    with RunGuard():
        assert execute(DockerBackend(), sandbox_spec(task, tmp_path), tmp_path).status == 0

    [cmd] = docker.runs()
    assert cmd[:2] == ["docker", "run"] and cmd[2] == "--cidfile" and cmd[4] == "--rm"
    assert stopped == []


def test_a_signal_before_the_container_exists_starts_nothing(
    task: LocalTask, tmp_path: Path, docker: FakeDocker
) -> None:
    with RunGuard() as guard:
        os.kill(os.getpid(), signal.SIGTERM)
        assert execute(DockerBackend(), sandbox_spec(task, tmp_path), tmp_path).status == 128 + signal.SIGTERM

    assert guard.signalled
    assert docker.commands == []
