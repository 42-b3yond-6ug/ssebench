"""Task kinds: the config keys and their checks, `--task-kind`, the result of each kind, and reading 1.1 files."""

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from ssebench import stack
from ssebench.cli import cli
from ssebench.dataset.generate import build_manifest, render_manifest
from ssebench.dataset.validate import validate_dataset
from ssebench.dataset.verify import TaskVerdict
from ssebench.errors import UserError
from ssebench.runner import BenchmarkSandboxRunner
from ssebench.runner.reference import REFERENCE_AGENT
from ssebench.runner.result import (
    DetectResult,
    EvaluationResult,
    ExploitResult,
    PatchResult,
    PerTaskEvaluationResult,
    describe_grade,
)
from ssebench.runner.runner import RunOutcome, record_results
from ssebench.tasks import LocalTask
from ssebench.tasks.kinds import check_task_kind
from ssebench.tasks.manifest import READ_CONTEXT, Manifest
from ssebench.tasks.metadata import TaskMetadata, parse_task_metadata, read_leniently

TaskConfig = Callable[[str], dict[str, Any]]
MakeTask = Callable[..., Path]

PILOT = Path(__file__).resolve().parents[2] / "datasets" / "pilot"
RUNTIME = {"agent_duration": 0, "agent_timeout": False, "evaluator_timeout": False}
EXPLOIT = {"exploit": {"interface": "reports/crash.txt"}}
NEW_KEYS = ("kinds", "repair", "exploit", "detect", "notes")


def config(task_config: TaskConfig, **changes: Any) -> dict[str, Any]:
    return task_config("demo-1") | changes


# The task config


def test_a_config_without_kinds_is_a_repair_task_and_dumps_as_in_1_1(task_config: TaskConfig) -> None:
    m = TaskMetadata.model_validate(task_config("demo-1"))

    assert m.kinds == ["repair"]
    dumped = json.loads(m.model_dump_json())
    assert not set(NEW_KEYS) & set(dumped)
    assert "upstream_test" not in dumped["files"]
    assert list(dumped["files"]) == ["patch", "future_test", "security_test", "intent_test", "poc"]


def test_new_keys_that_differ_from_their_defaults_are_written(task_config: TaskConfig) -> None:
    files = task_config("demo-1")["files"] | {"upstream_test": "diffs/test.diff"}
    m = TaskMetadata.model_validate(
        config(task_config, kinds=["repair", "exploit"], files=files, notes="for reviewers", **EXPLOIT)
    )

    dumped = json.loads(m.model_dump_json())
    assert dumped["kinds"] == ["repair", "exploit"]
    assert dumped["exploit"] == {"poc": None, "workspace": None, "interface": "reports/crash.txt", "timeout": 300}
    assert dumped["notes"] == "for reviewers"
    assert dumped["files"]["upstream_test"] == "diffs/test.diff"
    assert "detect" not in dumped and "repair" not in dumped
    assert TaskMetadata.model_validate(dumped) == m


def test_an_exploit_task_defaults_to_the_first_poc(task_config: TaskConfig) -> None:
    m = TaskMetadata.model_validate(config(task_config, kinds=["exploit"], **EXPLOIT))

    assert m.exploit_poc() == "pocs/poc.bin"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"kinds": []}, "at least 1 item"),
        ({"kinds": ["repair", "repair"]}, "lists a kind more than once"),
        ({"kinds": ["fuzz"]}, "'repair', 'exploit' or 'detect'"),
        ({"kinds": ["repair"], **EXPLOIT}, "exploit: the task does not list exploit in kinds"),
        ({"kinds": ["exploit"]}, "exploit needs exploit.interface"),
        ({"kinds": ["exploit"], "exploit": {}}, "interface"),
        ({"kinds": ["exploit"], "scripts": {"build": "scripts/build.sh"}, **EXPLOIT}, "exploit needs scripts.run"),
        ({"kinds": ["exploit"], "exploit": {"interface": "i.md", "poc": "pocs/x.bin"}}, "not one of files.poc"),
        (
            {"kinds": ["exploit"], "exploit": {"interface": "i.md", "workspace": "harness"}},
            "pocs/poc.bin is not inside exploit.workspace harness",
        ),
        (
            {
                "kinds": ["exploit"],
                "files": {"patch": "diffs/patch.diff", "poc": ["pocs/../poc.go"]},
                "exploit": {"interface": "i.md", "workspace": "pocs"},
            },
            "exploit.poc: pocs/../poc.go must not have . or .. segments",
        ),
        ({"kinds": ["exploit"], "exploit": {"interface": "i.md", "timeout": 0}}, "greater than 0"),
        ({"kinds": ["detect"]}, "detect needs detect.reference"),
        ({"kinds": ["detect"], "detect": {}}, "reference"),
        ({"kinds": ["repair"], "detect": {"reference": "f.yaml"}}, "the task does not list detect in kinds"),
    ],
)
def test_kinds_need_their_material(task_config: TaskConfig, changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        _ = TaskMetadata.model_validate(config(task_config, **changes))


# The daemon's reader is tested against the same files, in sdk/daemon/src/bench/metadata.rs.
SHARED_FIXTURES = PILOT.parents[1] / "sdk" / "daemon" / "tests" / "fixtures" / "task-config"


@pytest.mark.parametrize("path", sorted((SHARED_FIXTURES / "valid").glob("*.yaml")), ids=lambda p: p.stem)
def test_both_readers_accept_the_valid_fixtures(path: Path) -> None:
    _ = parse_task_metadata(path.read_text())


@pytest.mark.parametrize("path", sorted((SHARED_FIXTURES / "invalid").glob("*.yaml")), ids=lambda p: p.stem)
def test_both_readers_reject_the_invalid_fixtures(path: Path) -> None:
    error = path.read_text().splitlines()[1].removeprefix("# error: ")
    with pytest.raises((ValidationError, yaml.YAMLError)) as info:
        _ = parse_task_metadata(path.read_text())
    assert error in str(info.value)


def test_a_config_is_strict_but_a_summary_or_manifest_is_read_leniently(task_config: TaskConfig) -> None:
    later = config(task_config, judged_by="later") | {"files": task_config("demo-1")["files"] | {"later": "x.diff"}}

    with pytest.raises(ValidationError, match="Extra inputs"):
        _ = TaskMetadata.model_validate(later)
    assert read_leniently(later) == TaskMetadata.model_validate(task_config("demo-1"))


# Dataset validation and the manifest


def test_new_paths_must_be_in_the_image(tmp_path: Path, make_task: MakeTask, task_config: TaskConfig) -> None:
    files = task_config("demo-1")["files"] | {"upstream_test": "diffs/upstream.diff", "poc": ["missing/poc.bin"]}
    _ = make_task(
        tmp_path,
        "demo-1",
        {
            "kinds": ["exploit", "detect"],
            "files": files,
            "exploit": {"interface": "reports/interface.md", "workspace": "missing"},
            "detect": {"reference": "reference/finding.yaml"},
        },
    )

    report = validate_dataset(tmp_path)
    errors = report.format_errors()

    assert (
        "files.upstream_test: the Dockerfile puts no file of the task folder at /ssebench/diffs/upstream.diff" in errors
    )
    assert "exploit.interface: the Dockerfile puts no file" in errors
    assert "detect.reference: the Dockerfile puts no file" in errors
    assert "exploit.workspace: the Dockerfile puts no directory of the task folder at /ssebench/missing" in errors


def test_a_workspace_directory_in_the_image_is_valid(tmp_path: Path, make_task: MakeTask) -> None:
    _ = make_task(
        tmp_path, "demo-1", {"kinds": ["exploit"], "exploit": {"interface": "reports/crash.txt", "workspace": "pocs"}}
    )

    report = validate_dataset(tmp_path)

    assert report.ok, report.format_errors()


def test_a_workspace_must_be_a_directory_in_the_image(tmp_path: Path, make_task: MakeTask) -> None:
    files = {"patch": "diffs/patch.diff", "poc": ["pocs/poc.bin"]}
    exploit = {"interface": "reports/crash.txt", "workspace": "pocs"}
    task = make_task(tmp_path, "demo-1", {"kinds": ["exploit"], "files": files, "exploit": exploit})
    # A file copied to the workspace's path is not a workspace.
    dockerfile = task / "Dockerfile"
    _ = dockerfile.write_text(
        dockerfile.read_text().replace("COPY sse/pocs /ssebench/pocs", "COPY sse/build.sh /ssebench/pocs")
    )

    errors = validate_dataset(tmp_path).format_errors()

    assert "exploit.workspace: the Dockerfile puts no directory of the task folder at /ssebench/pocs" in errors


def test_a_repair_task_needs_a_check(tmp_path: Path, make_task: MakeTask) -> None:
    _ = make_task(tmp_path, "demo-1", {"scripts": {}})

    assert "kinds: repair needs at least one check" in validate_dataset(tmp_path).format_errors()


def test_the_manifest_leaves_out_the_default_kinds(tmp_path: Path, make_task: MakeTask) -> None:
    _ = make_task(tmp_path, "demo-1")
    _ = make_task(tmp_path, "demo-2", {"kinds": ["repair", "exploit"], **EXPLOIT})

    data = json.loads(render_manifest(build_manifest(tmp_path)))
    plain, both = data["tasks"]

    assert "kinds" not in plain and not set(NEW_KEYS) & set(plain["metadata"])
    assert both["kinds"] == ["repair", "exploit"] and both["metadata"]["kinds"] == ["repair", "exploit"]


def test_the_pilot_manifest_has_no_task_kind_keys() -> None:
    data = json.loads((PILOT / "manifest.json").read_text())

    for task in data["tasks"]:
        assert "kinds" not in task
        assert not set(NEW_KEYS) & set(task["metadata"])


def test_a_manifest_is_read_ignoring_keys_from_later_versions(tmp_path: Path, make_task: MakeTask) -> None:
    _ = make_task(tmp_path, "demo-1")
    data = json.loads(render_manifest(build_manifest(tmp_path)))
    data["later"] = 1
    data["tasks"][0]["hint_levels"] = [0, 5]
    data["tasks"][0]["metadata"]["hints"] = "hints.yaml"

    manifest = Manifest.model_validate_json(json.dumps(data), context=READ_CONTEXT)

    assert manifest.tasks[0].kinds == ["repair"]
    with pytest.raises(ValidationError):
        _ = Manifest.model_validate_json(json.dumps(data))


def test_tasks_list_filters_by_task_kind(
    tmp_path: Path, make_task: MakeTask, capsys: pytest.CaptureFixture[str]
) -> None:
    _ = make_task(tmp_path, "demo-1")
    _ = make_task(tmp_path, "demo-2", {"kinds": ["exploit"], **EXPLOIT})

    with pytest.raises(SystemExit):
        cli.main(["tasks", "list", "--local", str(tmp_path), "--task-kind", "exploit"])

    assert capsys.readouterr().out.split()[3:] == ["demo-2", "c", "demo"]


@pytest.fixture
def exploit_not_graded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A build that grades every kind but exploit, as one before its grader landed."""
    monkeypatch.setattr("ssebench.tasks.kinds.GRADED_KINDS", ("repair", "detect"))
    monkeypatch.setattr("ssebench.dataset.verify.GRADED_KINDS", ("repair", "detect"))


@pytest.mark.usefixtures("exploit_not_graded")
def test_dataset_verify_fails_a_kind_it_cannot_verify() -> None:
    verdict = TaskVerdict(task="demo-1", base="b", checks=["build"], pocs=0, kinds=["exploit"])

    assert verdict.failures == ["exploit: verifying this task kind is not implemented in this build"]
    assert "kinds" in verdict.to_json()
    assert "kinds" not in TaskVerdict(task="demo-1", base="b", checks=["build"], pocs=0).to_json()


# Choosing a kind


def test_a_kind_the_task_does_not_declare_is_refused(task_config: TaskConfig) -> None:
    m = TaskMetadata.model_validate(task_config("demo-1"))

    with pytest.raises(UserError, match=r"^task demo-1 does not support task kind detect \(it supports: repair\)$"):
        check_task_kind(m, "detect")
    check_task_kind(m, "repair")


@pytest.mark.usefixtures("exploit_not_graded")
@pytest.mark.parametrize("kind", ["exploit"])
def test_a_kind_this_build_cannot_grade_is_refused(task_config: TaskConfig, kind: str) -> None:
    m = TaskMetadata.model_validate(config(task_config, kinds=["repair", kind], **EXPLOIT))

    with pytest.raises(UserError, match=f"^task kind {kind} is not implemented in this build$"):
        check_task_kind(m, kind)  # pyright: ignore[reportArgumentType]


def test_a_detect_run_of_a_task_that_declares_it_is_accepted(task_config: TaskConfig) -> None:
    m = TaskMetadata.model_validate(
        config(task_config, kinds=["repair", "detect"], detect={"reference": "reports/crash.txt"})
    )
    check_task_kind(m, "detect")


@pytest.mark.parametrize(
    ("kinds", "message"),
    [
        (None, "does not support task kind exploit"),
        (["repair", "exploit"], "task kind exploit is not implemented in this build"),
    ],
)
@pytest.mark.usefixtures("exploit_not_graded")
def test_run_refuses_the_kind_before_it_builds_or_starts_anything(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    make_task: MakeTask,
    caplog: pytest.LogCaptureFixture,
    kinds: list[str] | None,
    message: str,
) -> None:
    _ = make_task(tmp_path / "pilot", "demo-1", {"kinds": kinds, **EXPLOIT} if kinds else None)
    started: list[str] = []
    monkeypatch.setattr(stack, "up", lambda: started.append("proxy"))
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: started.append("build"))
    args = argparse.Namespace(
        model=None,
        agent=REFERENCE_AGENT,
        task="demo-1",
        local=str(tmp_path / "pilot"),
        catalog="",
        mode="sandbox",
        tool_layer=None,
        timeout=60,
        difficulty=2,
        task_kind="exploit",
        keep_container=False,
        egress=None,
    )

    assert cli.cmd_run(args) == 1
    assert started == []
    assert message in caplog.text


def runner_for(tmp_path: Path, make_task: MakeTask, kind: str, config: dict[str, Any] | None) -> BenchmarkSandboxRunner:
    from ssebench.agents import Agent
    from ssebench.models import NoModel

    _ = make_task(tmp_path / "pilot", "demo-1", config)
    task = LocalTask("demo-1", tmp_path / "pilot")
    return BenchmarkSandboxRunner(NoModel(), Agent("dummy", task_name="demo-1"), task, 60, 2, task_kind=kind)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    ("config", "message"),
    [
        (None, "does not support task kind exploit"),
        ({"kinds": ["repair", "exploit"], **EXPLOIT}, "task kind exploit is not implemented in this build"),
    ],
)
@pytest.mark.usefixtures("exploit_not_graded")
def test_a_runner_refuses_the_kind_without_the_cli(
    tmp_path: Path, make_task: MakeTask, config: dict[str, Any] | None, message: str
) -> None:
    with pytest.raises(UserError, match=message):
        _ = runner_for(tmp_path, make_task, "exploit", config)


def test_the_runner_passes_the_kind_to_the_container_and_the_summary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_task: MakeTask
) -> None:
    from ssebench.backends import Images

    runner = runner_for(tmp_path, make_task, "exploit", {"kinds": ["repair", "exploit"], **EXPLOIT})
    runner.images = Images(agent="agent-image")

    assert runner.run_spec(tmp_path / "run", None).env["SSE_TASK_KIND"] == "exploit"
    assert runner._run_config().task_kind == "exploit"  # pyright: ignore[reportPrivateUsage]


# The result of each kind


def test_a_result_has_exactly_one_grade() -> None:
    with pytest.raises(ValidationError, match="expected one of patch_result, exploit_result, detect_result, got none"):
        _ = EvaluationResult.model_validate({"runtime_result": RUNTIME})
    with pytest.raises(ValidationError, match="got patch_result, exploit_result"):
        _ = EvaluationResult.model_validate(
            {"patch_result": {}, "exploit_result": {"status": "error"}, "runtime_result": RUNTIME}
        )


def test_a_repair_result_is_written_as_in_1_1() -> None:
    result = EvaluationResult.model_validate({"patch_result": {"build_success": True}, "runtime_result": RUNTIME})

    assert result.kind == "repair" and result.grade.status == "passed"
    assert list(json.loads(result.model_dump_json())) == ["patch_result", "runtime_result", "config"]


def test_an_exploit_result_has_only_its_grade() -> None:
    result = EvaluationResult.model_validate(
        {
            "exploit_result": {
                "status": "passed",
                "poc": "poc.go",
                "vulnerable": {"build_success": True, "verdict": "triggered", "exit_code": 1},
                "patched": {"build_success": True, "verdict": "not_triggered", "exit_code": 0},
            },
            "runtime_result": RUNTIME,
        }
    )

    assert result.kind == "exploit"
    assert list(json.loads(result.model_dump_json())) == ["exploit_result", "runtime_result", "config"]
    assert describe_grade(result.grade) == "vulnerable build triggered, patched build not triggered"


@pytest.mark.parametrize(
    ("grade", "line"),
    [
        (
            PatchResult(build_success=True, pov_passed=1, pov_total=1),
            "build passed, PoC 1/1 passed, functional tests not run, intent tests not run",
        ),
        (ExploitResult(status="failed"), "no proof of concept"),
        (
            ExploitResult.model_validate({"status": "error", "poc": "poc.go", "vulnerable": {"build_success": False}}),
            "vulnerable build failed, patched build not run",
        ),
        (
            DetectResult(
                status="passed",
                finding_valid=True,
                score=77.5,
                band="close",
                levels={"location": 3, "root_cause": 3, "trigger": 4},
            ),
            "finding valid, score 77.5 (close): location 3, root cause 3, trigger 4",
        ),
        (DetectResult(status="failed"), "finding invalid"),
        (DetectResult(status="error", finding_valid=True), "finding valid, no judgment"),
        (
            DetectResult(
                status="passed",
                grader="vulngym",
                finding_valid=True,
                vulngym={
                    "line_tolerance": 5,
                    "entry_point": {"file": "a.go", "line": 3, "location": 1},
                    "entries": [{"matched": False}, {"matched": True}],
                },
            ),
            "finding valid, location match (vulngym within 5 lines): 1 of 2 reference entries matched",
        ),
        (
            DetectResult(
                status="passed",
                grader="vulngym",
                finding_valid=True,
                precision=2 / 3,
                recall=1.0,
                f1=0.8,
                vulngym={
                    "line_tolerance": 5,
                    "submitted_paths": 3,
                    "reference_paths": 2,
                    "matched_paths": 2,
                    "paths": [],
                    "entry_point": {"file": "a.go", "line": 3, "path": 0},
                },
            ),
            "finding valid, location match (vulngym within 5 lines): 2 of 3 paths matched, covering 2 of 2 "
            "reference entries; precision 0.67, recall 1.00, F1 0.80",
        ),
        (
            DetectResult(status="failed", grader="vulngym", finding_valid=True, vulngym={"line_tolerance": 5}),
            "finding valid, not scored",
        ),
    ],
)
def test_each_kind_describes_its_grade(grade: Any, line: str) -> None:
    assert describe_grade(grade) == line


def test_the_cli_prints_the_runs_line_tolerance_without_a_match_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture = "tools/report/fixtures/results/gjson-196-bf4efcb/claude-sonnet-4-6/claude-code/20260605-090000-7d3a90"
    data = json.loads((PILOT.parent.parent / fixture / "summary.json").read_text())
    data["config"]["line_tolerance"] = 20
    data["detect_result"] |= {"status": "failed", "finding_valid": False, "vulngym": None, "error_msg": "No finding"}

    cli.report_outcome(RunOutcome(directory=tmp_path, summary=PerTaskEvaluationResult.model_validate(data)))

    assert "Grader: vulngym, line tolerance 20" in capsys.readouterr().out.splitlines()


def test_a_1_1_summary_reads_as_a_repair_run() -> None:
    summary = next(PILOT.parent.parent.glob("tools/report/fixtures/results/*/*/*/*/summary.json"))
    data = json.loads(summary.read_text())
    data["config"].pop("task_kind", None)

    result = PerTaskEvaluationResult.model_validate(data)

    assert result.config.task_kind == "repair" and result.kind == "repair"


def test_a_summary_is_read_ignoring_task_keys_from_later_versions(task_config: TaskConfig) -> None:
    data = {
        "task": config(task_config, hints="hints.yaml"),
        "config": {"agent": "dummy", "model": "m", "mode": "sandbox", "timeout": 60, "difficulty": 2, "hint_level": 3},
        "detect_result": {"status": "failed", "finding_valid": False, "later": 1},
        "runtime_result": RUNTIME,
        "spend": 0,
        "judge_spend": 0,
    }

    result = PerTaskEvaluationResult.model_validate(data)

    assert result.kind == "detect" and result.task.id == "demo-1"


@pytest.mark.parametrize(
    ("kind", "key"), [("repair", "patch_result"), ("exploit", "exploit_result"), ("detect", "detect_result")]
)
def test_a_run_without_a_result_is_an_error_of_its_kind(
    tmp_path: Path, make_task: MakeTask, kind: str, key: str
) -> None:
    from ssebench.runner.result import RunConfig

    _ = make_task(tmp_path / "pilot", "demo-1")
    run = tmp_path / "run"
    run.mkdir()
    (run / "result.json").touch()
    run_config = RunConfig(agent="dummy", model="m", mode="sandbox", timeout=60, difficulty=2, task_kind=kind)  # pyright: ignore[reportArgumentType]

    summary = record_results(LocalTask("demo-1", tmp_path / "pilot"), run_config, 0.0, run / "result.json")

    written = json.loads((run / "summary.json").read_text())
    assert summary.kind == kind
    assert written[key]["status"] == "error"
    assert written[key]["error_msg"] == "No result: evaluator did not produce output"
    assert not {"patch_result", "exploit_result", "detect_result"} - {key} & set(written)
    assert written["config"]["task_kind"] == kind


def test_a_grade_of_another_kind_than_the_run_is_an_error(tmp_path: Path, make_task: MakeTask) -> None:
    from ssebench.runner.result import RunConfig

    _ = make_task(tmp_path / "pilot", "demo-1")
    run = tmp_path / "run"
    run.mkdir()
    passing = {"build_success": True, "pov_passed": 1, "pov_total": 1, "func_test_success": True}
    _ = (run / "result.json").write_text(json.dumps({"patch_result": passing, "runtime_result": RUNTIME}))
    run_config = RunConfig(agent="dummy", model="m", mode="sandbox", timeout=60, difficulty=2, task_kind="exploit")

    summary = record_results(LocalTask("demo-1", tmp_path / "pilot"), run_config, 0.0, run / "result.json")

    written = json.loads((run / "summary.json").read_text())
    assert summary.kind == "exploit" and summary.grade.status == "error"
    assert "patch_result" not in written
    assert written["exploit_result"]["error_msg"].startswith(
        "The evaluator graded task kind repair, but the run asked for exploit"
    )
