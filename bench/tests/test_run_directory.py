"""The run directory: one for each run, the grade and the logs root-only in the container, the agent's files
apart, the summary beside them, and the reference patch added from the task folder once the run is over."""

import errno
import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sse.verdict import RESULT_KEYS, TaskKind

from ssebench.agents import Agent
from ssebench.backends import (
    ARCHIVE_PATH,
    DIFFICULTY_LABEL,
    HINT_LEVEL_LABEL,
    RESULTS_LABEL,
    RESULTS_PATH,
    TASK_KIND_LABEL,
    DockerBackend,
    Images,
)
from ssebench.cli.runs import MAX_SUMMARY_BYTES, past_run
from ssebench.errors import UserError
from ssebench.models import NoModel
from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
from ssebench.runner import runner as runner_module
from ssebench.runner.layout import LATEST, find_summaries, staging_dir
from ssebench.runner.result import RunConfig
from ssebench.runner.runner import (
    prepare_run_directory,
    read_reference_patch,
    record_results,
    save_reference_patch,
    settle_run_directory,
)
from ssebench.tasks import LocalTask

from .conftest import FakeDocker

TASK = "demo-1"


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK)
    return LocalTask(TASK, dataset)


def options(cmd: list[str], flag: str) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg == flag]


@pytest.mark.parametrize(("total", "free", "starts"), [(10**12, 10**6, False), (10**12, 10**9, True), (0, 0, True)])
def test_no_run_starts_on_a_disk_that_cannot_hold_its_results(
    total: int, free: int, starts: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Path] = []

    def disk_usage(path: Path) -> SimpleNamespace:
        asked.append(path)
        return SimpleNamespace(total=total, free=free)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    run_dir = tmp_path / "results" / TASK / "m" / "a" / "r"

    if starts:
        _ = prepare_run_directory(run_dir)
    else:
        with pytest.raises(UserError, match="Only 0 MiB are free .* needs 200 MiB for its results"):
            _ = prepare_run_directory(run_dir)

    assert asked == [tmp_path]
    assert (tmp_path / "results").exists() is starts


def test_the_container_mounts_a_staged_run_directory_that_names_no_task(task: LocalTask, tmp_path: Path) -> None:
    # The container reads its mounts' host paths in /proc/self/mountinfo; below hint level 5 the task ID is secret.
    runner = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name=TASK), task, 60, 2)
    runner.images = Images(agent="registry.test/image")
    run_dir = tmp_path / "results" / TASK / "none" / "dummy" / "run-1"
    staging = staging_dir(tmp_path / "results")

    result = prepare_run_directory(run_dir, staging)
    cmd = DockerBackend().run_command(runner.run_spec(run_dir, None))

    assert run_dir.is_symlink() and run_dir.resolve() == staging.resolve() and result.read_text() == ""
    assert options(cmd, "-v") == [
        f"{staging.resolve()}:{RESULTS_PATH}",
        f"{staging.resolve() / 'archive'}:{ARCHIVE_PATH}",
    ]
    assert TASK not in " ".join(options(cmd, "-v"))
    assert f"{RESULTS_LABEL}={run_dir}" in options(cmd, "--label")

    _ = (run_dir / "archive" / "dialog.jsonl").write_text("{}\n")
    settle_run_directory(run_dir)

    assert run_dir.is_dir() and not run_dir.is_symlink() and not staging.exists()
    assert (run_dir / "archive" / "dialog.jsonl").read_text() == "{}\n"
    settle_run_directory(run_dir)
    assert run_dir.is_dir()


GRADED = json.dumps(
    {
        "patch_result": {"build_success": True, "pov_passed": 1, "pov_total": 1, "func_test_success": True},
        "runtime_result": {"agent_duration": 1, "agent_timeout": False, "evaluator_timeout": False},
    }
)


def test_a_kept_run_is_recorded_while_its_container_still_runs(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    found: list[dict[str, Any]] = []
    untouched: list[str] = []

    def kept_container(cmd: list[str]) -> int:
        [results] = [Path(v.removesuffix(f":{RESULTS_PATH}")) for v in options(cmd, "-v") if v.endswith(RESULTS_PATH)]
        _ = (results / "result.json").write_text(GRADED)
        for _ in range(500):
            if summaries := find_summaries(tmp_path / "results"):
                found.extend(json.loads(path.read_text()) for path in summaries)
                untouched.append((results / "result.json").read_text())
                break
            time.sleep(0.01)
        return 143

    docker.on_run = kept_container
    runner = BenchmarkSandboxRunner(
        NoModel(), Agent("dummy", task_name=TASK), task, 60, 2, keep_container=True, run_id="r"
    )
    runner.images = Images(agent="registry.test/image")

    outcome = runner.run()

    [early] = found
    assert early["run_id"] == "r"
    assert early["patch_result"]["status"] == outcome.summary.grade.status == "passed"
    assert untouched == [GRADED]
    assert find_summaries(tmp_path / "results") == [outcome.directory / "summary.json"]


def test_a_proxy_that_is_gone_does_not_hold_up_the_end_of_a_kept_run(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runner_module, "GRADE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(runner_module, "SPEND_RETRY_SECONDS", 60)
    asked: list[int] = []

    def unreachable(_model: NoModel, attempts: int = 30) -> None:
        asked.append(attempts)

    monkeypatch.setattr(NoModel, "get_spend", unreachable)

    def kept_container(cmd: list[str]) -> int:
        [results] = [Path(v.removesuffix(f":{RESULTS_PATH}")) for v in options(cmd, "-v") if v.endswith(RESULTS_PATH)]
        _ = (results / "result.json").write_text(GRADED)
        while not asked:
            time.sleep(0.01)
        return 0

    docker.on_run = kept_container
    runner = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name=TASK), task, 60, 2, keep_container=True)
    runner.images = Images(agent="registry.test/image")

    started = time.monotonic()
    assert runner.run().summary.grade.status == "passed"
    assert time.monotonic() - started < 30
    assert asked == [1, 30]


FAILED = GRADED.replace('"build_success": true', '"build_success": false')


@pytest.mark.parametrize(
    ("result", "graded_after_the_stop", "grade"),
    [(FAILED, True, "error"), (FAILED, False, "failed"), (GRADED, True, "passed")],
)
def test_a_grading_that_was_stopped_does_not_blame_the_model(
    result: str,
    graded_after_the_stop: bool,
    grade: str,
    task: LocalTask,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker: FakeDocker,
) -> None:
    monkeypatch.chdir(tmp_path)
    now = time.time()
    monkeypatch.setattr(runner_module, "stopped_at", lambda: now)

    def container(cmd: list[str]) -> int:
        [results] = [Path(v.removesuffix(f":{RESULTS_PATH}")) for v in options(cmd, "-v") if v.endswith(RESULTS_PATH)]
        _ = (results / "result.json").write_text(result)
        graded_at = now + (1 if graded_after_the_stop else -1)
        os.utime(results / "result.json", (graded_at, graded_at))
        return 0

    docker.on_run = container

    summary = sandbox(task, "r").run().summary

    assert summary.grade.status == grade
    assert ("The run was stopped" in (summary.grade.error_msg or "")) is (grade == "error")


def test_a_link_to_a_run_does_not_count_it_twice(tmp_path: Path) -> None:
    root, elsewhere = tmp_path / "results", tmp_path / "elsewhere"
    for directory in (root / "t" / "m" / "a" / "r1", elsewhere):
        directory.mkdir(parents=True)
        _ = (directory / "summary.json").write_text("{}")
    (root / "t" / "m" / "a" / "best").symlink_to("r1")
    (root / "other").symlink_to(elsewhere)

    assert find_summaries(root) == [root / "t" / "m" / "a" / "r1" / "summary.json"]


def test_a_staged_run_never_reuses_a_run_directory(tmp_path: Path) -> None:
    run_dir = tmp_path / "group" / "run"
    run_dir.mkdir(parents=True)

    with pytest.raises(UserError, match="already has results"):
        _ = prepare_run_directory(run_dir, staging_dir(tmp_path))

    assert not (tmp_path / ".staging").exists() or not list((tmp_path / ".staging").iterdir())


def test_the_container_labels_name_the_task_kind_hint_level_and_difficulty(task: LocalTask, tmp_path: Path) -> None:
    # The web UI shows a running run's settings from its labels: the summary comes only when the run ends.
    runner = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name=TASK), task, 60, 3, hint_level=0)
    runner.images = Images(agent="registry.test/image")

    labels = options(DockerBackend().run_command(runner.run_spec(tmp_path / "run", None)), "--label")

    assert {f"{TASK_KIND_LABEL}=repair", f"{HINT_LEVEL_LABEL}=0", f"{DIFFICULTY_LABEL}=3"} <= set(labels)


def test_a_task_without_a_folder_saves_no_reference_patch(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(task, "task_folder", lambda: None)
    save_reference_patch(read_reference_patch(task), tmp_path)
    assert not (tmp_path / "reference.patch").exists()


@pytest.mark.parametrize("change", ["removed", "rewritten"])
def test_a_run_is_recorded_with_the_task_it_ran_when_the_task_folder_changes_meanwhile(
    change: str,
    task: LocalTask,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    docker: FakeDocker,
    make_task: Callable[..., Path],
) -> None:
    monkeypatch.chdir(tmp_path)
    grade = Containers(True)

    def switch_branch(cmd: list[str]) -> int:
        if change == "removed":
            shutil.rmtree(task.task_path)
        else:
            folder = make_task(tmp_path / "pilot", TASK, {"language": "go", "sanitizer": None})
            _ = (folder / "sse/diffs/patch.diff").write_text("another fix\n")
        return grade(cmd)

    docker.on_run = switch_branch

    outcome = sandbox(task, "r1").run()

    summary = json.loads((outcome.directory / "summary.json").read_text())
    assert summary["patch_result"]["pov_passed"] == 1
    assert summary["task"]["language"] == "c"
    assert (outcome.directory / "reference.patch").read_text() == "fix\n"


def test_a_reference_patch_that_cannot_be_saved_does_not_stop_the_recording(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    save_reference_patch(b"fix\n", tmp_path / "gone")

    assert "Could not save the reference patch" in caplog.text


def test_the_result_is_replaced_not_rewritten(task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # In the container, root writes result.json: the host user cannot write to it, only replace it.
    monkeypatch.chdir(tmp_path)
    result = tmp_path / "result.json"
    _ = result.write_text(
        '{"patch_result": {"build_success": true}, '
        '"runtime_result": {"agent_duration": 1, "agent_timeout": false, "evaluator_timeout": false}}'
    )
    result.chmod(0o444)
    config = RunConfig(agent="dummy", model="none", mode="sandbox", timeout=60, difficulty=2)

    record_results(task, config, 0.0, result)

    assert '"agent":"dummy"' in result.read_text()
    assert (tmp_path / "summary.json").is_file()


@pytest.mark.parametrize("damage", ["link removed", "task folder renamed", "results removed", "results renamed"])
def test_a_run_whose_directory_is_moved_or_removed_meanwhile_is_still_recorded(
    damage: str, task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    monkeypatch.chdir(tmp_path)
    grade = Containers(True)
    results = tmp_path / "results"

    def container(cmd: list[str]) -> int:
        status = grade(cmd)
        match damage:
            case "link removed":
                (results / TASK / "none" / "dummy" / "r1").unlink()
            case "task folder renamed":
                _ = (results / TASK).rename(results / "old")
            case "results removed":
                shutil.rmtree(results)
            case _:
                _ = results.rename(tmp_path / "old")
        return status

    docker.on_run = container

    outcome = sandbox(task, "r1").run()

    assert outcome.directory.is_dir() and not outcome.directory.is_symlink()
    summary = json.loads((outcome.directory / "summary.json").read_text())
    if damage in ("link removed", "task folder renamed"):  # the files are still under results/
        assert summary["patch_result"]["pov_passed"] == 1
        assert (outcome.directory / "final.patch").read_text() == "patch 1\n"
    else:
        assert summary["patch_result"]["status"] == "error"
        assert (
            summary["patch_result"]["error_msg"] == "No result: result.json cannot be read: No such file or directory"
        )


@pytest.mark.parametrize("content", ['{"patch_result": {"build_succ', '{"score": 1}', "\udcff"])
def test_a_result_that_is_not_a_grade_is_kept_and_the_run_is_recorded_as_an_error(
    content: str, task: LocalTask, tmp_path: Path
) -> None:
    result = tmp_path / "result.json"
    _ = result.write_text(content, errors="surrogateescape")
    before = result.read_bytes()
    config = RunConfig(agent="dummy", model="none", mode="sandbox", timeout=60, difficulty=2)

    early = record_results(task, config, 0.5, result, container_over=False)
    assert early.grade.error_msg == "No result: result.json is not a grade"
    assert result.read_bytes() == before

    summary = record_results(task, config, 0.5, result)

    assert summary.spend == 0.5
    assert summary.grade.status == "error"
    assert summary.grade.error_msg == "No result: result.json is not a grade; it is kept as result.invalid.json"
    assert (tmp_path / "result.invalid.json").read_bytes() == before
    assert json.loads((tmp_path / "summary.json").read_text())["spend"] == 0.5


def test_a_full_disk_leaves_the_summary_in_the_error(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = tmp_path / "result.json"
    grade = (
        '{"patch_result": {"build_success": true}, '
        '"runtime_result": {"agent_duration": 1, "agent_timeout": false, "evaluator_timeout": false}}'
    )
    _ = result.write_text(grade)
    config = RunConfig(agent="dummy", model="none", mode="sandbox", timeout=60, difficulty=2)

    def full(self: Path, data: str, *args: object, **kwargs: object) -> int:
        self.touch()
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_text", full)

    with pytest.raises(UserError, match="No space left on device") as error:
        _ = record_results(task, config, 0.5, result)

    summary = json.loads(str(error.value).splitlines()[-1])
    assert summary["spend"] == 0.5 and summary["patch_result"]["build_success"] is True
    assert result.read_text() == grade
    assert [p.name for p in tmp_path.iterdir() if p.is_file()] == ["result.json"]


@pytest.mark.parametrize("kind", ["repair", "exploit", "detect"])
def test_a_run_whose_check_printed_without_end_is_still_listed(kind: TaskKind, task: LocalTask, tmp_path: Path) -> None:
    run = tmp_path / "results" / TASK / "m" / "dummy" / "r1"
    run.mkdir(parents=True)
    log = "first line\n" + "\x1b" * (MAX_SUMMARY_BYTES // 4) + "\nlast line"
    grade = {"status": "failed", "error_msg": "Function test failed", "error_log": log}
    runtime = {"agent_duration": 1, "agent_timeout": False, "evaluator_timeout": False}
    _ = (run / "result.json").write_text(json.dumps({RESULT_KEYS[kind]: grade, "runtime_result": runtime}))
    config = RunConfig(agent="dummy", model="m", mode="sandbox", timeout=60, difficulty=2, task_kind=kind)

    summary = record_results(task, config, 0.5, run / "result.json", "r1")

    kept = summary.grade.error_log
    assert kept is not None and kept.startswith("first line\n") and kept.endswith("\nlast line")
    assert "characters left out; result.json has more of them" in kept
    assert json.loads((run / "result.json").read_text())[RESULT_KEYS[kind]]["error_log"] == log
    assert [found["run_id"] for found in map(past_run, [run / "summary.json"]) if found] == ["r1"]


def record_with_plugin_report(task: LocalTask, run_dir: Path, report: str | bytes | None) -> dict[str, Any]:
    result = run_dir / "result.json"
    _ = result.write_text(
        '{"patch_result": {"build_success": true}, '
        '"runtime_result": {"agent_duration": 1, "agent_timeout": false, "evaluator_timeout": false}}'
    )
    if report is not None:
        (run_dir / "plugins").mkdir()
        content = report if isinstance(report, bytes) else report.encode()
        _ = (run_dir / "plugins" / "results.json").write_bytes(content)
    config = RunConfig(agent="dummy", model="none", mode="sandbox", timeout=60, difficulty=2)
    record_results(task, config, 0.0, result)
    return json.loads((run_dir / "summary.json").read_text())


def test_the_summary_records_a_skipped_plugin_with_its_reason(task: LocalTask, tmp_path: Path) -> None:
    report = json.dumps(
        [
            {
                "name": "oracle",
                "hook": "after-grading",
                "status": "skipped",
                "exit_code": 0,
                "duration_seconds": 0.05,
                "started": True,
                "reason": "No LLM configured (SSE_API_KEY, SSE_BASE_URL unset)",
            }
        ]
    )
    (tmp_path / "archive").mkdir()

    summary = record_with_plugin_report(task, tmp_path, report)

    [plugin] = summary["plugin_results"]
    assert plugin["name"] == "oracle"
    assert plugin["status"] == "skipped"
    assert plugin["reason"] == "No LLM configured (SSE_API_KEY, SSE_BASE_URL unset)"


@pytest.mark.parametrize("report", [None, "not json", '{"name": "oracle"}', b"\xff"])
def test_a_missing_or_unreadable_plugin_report_leaves_the_summary_without_plugin_results(
    task: LocalTask, tmp_path: Path, report: str | bytes | None
) -> None:
    (tmp_path / "archive").mkdir()

    assert record_with_plugin_report(task, tmp_path, report)["plugin_results"] == []


@pytest.mark.parametrize("planted", ["fifo", "link", "forged", "not UTF-8"])
def test_the_summary_ignores_a_plugin_report_that_the_agent_wrote(
    task: LocalTask, tmp_path: Path, planted: str
) -> None:
    forged = '[{"name": "oracle", "hook": "after-grading", "status": "ok"}]'
    report = tmp_path / "archive" / "plugins" / "results.json"
    report.parent.mkdir(parents=True)
    if planted == "fifo":
        os.mkfifo(report)
        # Without a writer, a reader of the FIFO would hang this test instead of failing it.
        threading.Thread(target=report.write_text, args=(forged,), daemon=True).start()
    elif planted == "link":
        _ = (tmp_path / "elsewhere.json").write_text(forged)
        report.symlink_to(tmp_path / "elsewhere.json")
    else:
        _ = report.write_bytes(forged.encode() if planted == "forged" else b"\xff")

    assert record_with_plugin_report(task, tmp_path, None)["plugin_results"] == []


def test_both_sidecar_containers_mount_the_results(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = BenchmarkSidecarRunner(NoModel(), Agent("dummy", task_name=TASK), task, 60, 2, run_id="r1")
    runner.images = Images(agent="registry.test/agent", environment="registry.test/environment")

    runner.run()

    runs = docker.runs()
    assert len(runs) == 2
    run_dir = tmp_path / "results" / TASK / "none" / "dummy" / "r1"
    # Both mount the same staged directory, which names no task and took the run directory's place after.
    [staged] = {
        m.removesuffix(f":{RESULTS_PATH}") for cmd in runs for m in options(cmd, "-v") if m.endswith(RESULTS_PATH)
    }
    assert TASK not in staged and Path(staged).parent == (tmp_path / "results" / ".staging").resolve()
    for cmd in runs:
        assert f"{staged}/archive:{ARCHIVE_PATH}" in options(cmd, "-v")
    assert run_dir.is_dir() and not run_dir.is_symlink() and not Path(staged).exists()
    assert (run_dir / "reference.patch").read_text() == "fix\n"


class Containers:
    """The task containers of a run, each writing the grade the test chose for it."""

    def __init__(self, *grades: bool) -> None:
        self.grades = list(grades)
        self.finished = 0

    def __call__(self, cmd: list[str]) -> int:
        [mount] = [v for v in options(cmd, "-v") if v.endswith(f":{RESULTS_PATH}")]
        run_dir = Path(mount.removesuffix(f":{RESULTS_PATH}"))
        self.finished += 1
        _ = (run_dir / "final.patch").write_text(f"patch {self.finished}\n")
        passed = self.grades[self.finished - 1]
        grade: dict[str, Any] = {
            "patch_result": {"build_success": True, "pov_passed": int(passed), "pov_total": 1},
            "runtime_result": {"agent_duration": 1, "agent_timeout": False, "evaluator_timeout": False},
        }
        _ = (run_dir / "result.json").write_text(json.dumps(grade))
        return 0


def run_twice(
    task: LocalTask,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_runner: Callable[..., object],
    docker: FakeDocker,
) -> Path:
    monkeypatch.chdir(tmp_path)
    docker.on_run = Containers(False, True)
    for run_id in ("first", "second"):
        make_runner(run_id).run()  # pyright: ignore[reportAttributeAccessIssue]
    return tmp_path / "results" / TASK / "none" / "dummy"


def sandbox(task: LocalTask, run_id: str | None = None) -> BenchmarkSandboxRunner:
    runner = BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name=TASK), task, 60, 2, run_id=run_id)
    runner.images = Images(agent="registry.test/image")
    return runner


def test_two_runs_of_the_same_task_model_and_agent_both_keep_their_results(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    group = run_twice(task, monkeypatch, tmp_path, lambda run_id: sandbox(task, run_id), docker)

    assert sorted(p.name for p in group.iterdir()) == ["first", LATEST, "second"]
    for run_id, passed, patch in (("first", 0, "patch 1\n"), ("second", 1, "patch 2\n")):
        run = group / run_id
        assert json.loads((run / "result.json").read_text())["patch_result"]["pov_passed"] == passed
        assert (run / "final.patch").read_text() == patch
        assert (run / "reference.patch").read_text() == "fix\n"
        summary = json.loads((run / "summary.json").read_text())
        assert summary["run_id"] == run_id
        assert summary["patch_result"]["pov_passed"] == passed
        assert summary["started_at"].endswith("Z")
    first, second = (json.loads((group / r / "summary.json").read_text())["started_at"] for r in ("first", "second"))
    assert first <= second
    assert (group / LATEST).readlink() == Path("second")


def test_a_second_run_with_the_same_id_is_refused_and_leaves_the_first_alone(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, docker: FakeDocker
) -> None:
    monkeypatch.chdir(tmp_path)
    docker.on_run = Containers(True, True)
    sandbox(task, "same").run()
    before = (tmp_path / "results" / TASK / "none" / "dummy" / "same" / "summary.json").read_text()

    with pytest.raises(UserError, match="already has results"):
        sandbox(task, "same").run()

    assert (tmp_path / "results" / TASK / "none" / "dummy" / "same" / "summary.json").read_text() == before


@pytest.mark.parametrize(
    ("error", "message"),
    [(FileExistsError, "already has results"), (PermissionError, "Could not create the run directory")],
)
def test_a_staged_run_that_cannot_link_its_directory_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[OSError], message: str
) -> None:
    # FileExistsError: a run with the same run ID linked the run directory between the check and the link.
    def refuse(self: Path, target: str, target_is_directory: bool = False) -> None:
        raise error("taken")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    staging = staging_dir(tmp_path / "results")

    with pytest.raises(UserError, match=message):
        _ = prepare_run_directory(tmp_path / "results" / TASK / "m" / "a" / "r", staging)

    assert not staging.exists()


def test_a_staged_run_settles_under_a_linked_results_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir()
    (tmp_path / "results").symlink_to(real, target_is_directory=True)
    run_dir = tmp_path / "results" / TASK / "m" / "a" / "r"
    staging = staging_dir(tmp_path / "results")
    _ = prepare_run_directory(run_dir, staging)
    assert run_dir.resolve() == staging.resolve()

    # The move fails: the run directory links to the files again, by a path that still resolves.
    monkeypatch.setattr(Path, "rename", lambda self, target: (_ for _ in ()).throw(OSError("busy")))
    settle_run_directory(run_dir)
    assert run_dir.is_symlink() and run_dir.resolve() == staging.resolve()

    # And when linking fails too, nothing escapes: the runner still records the run.
    def refuse(self: Path, target: str, target_is_directory: bool = False) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    settle_run_directory(run_dir)
    assert not run_dir.exists() and staging.exists()

    monkeypatch.undo()
    other = tmp_path / "results" / TASK / "m" / "a" / "s"
    _ = prepare_run_directory(other, staging_dir(tmp_path / "results"))
    settle_run_directory(other)
    assert other.is_dir() and not other.is_symlink() and (real / TASK / "m" / "a" / "s" / "archive").is_dir()
