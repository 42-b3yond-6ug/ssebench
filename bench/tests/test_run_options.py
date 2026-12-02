"""`ssebench run --backend`, `--prebuilt`, `--egress` and `--require-pass`, and the settings that stand for them."""

import argparse
import json
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from ssebench import paths, stack
from ssebench.agents import Agent, AgentError
from ssebench.backends import DockerBackend, Images
from ssebench.backends.base import AGENT_SETTINGS_FILE, write_agent_settings
from ssebench.cli import cli
from ssebench.models import NoModel
from ssebench.runner import BenchmarkSandboxRunner, RunOutcome
from ssebench.runner.reference import REFERENCE_AGENT
from ssebench.runner.result import EvaluationResult, FrameworkResult, PerTaskEvaluationResult, RunConfig
from ssebench.tasks import LocalTask

TASK = "demo-1"


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK)
    return LocalTask(TASK, dataset)


def run_args(local: Path, **overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "model": None,
        "agent": REFERENCE_AGENT,
        "task": TASK,
        "local": str(local),
        "catalog": "",
        "mode": "sandbox",
        "tool_layer": None,
        "timeout": 60,
        "difficulty": 2,
        "keep_container": False,
        "egress": None,
    }
    return argparse.Namespace(**(defaults | overrides))


def outcome(task: LocalTask, directory: Path, patch_result: dict[str, object]) -> RunOutcome:
    """A finished run with that grade."""
    runtime = {"agent_duration": 0, "agent_timeout": False, "evaluator_timeout": False}
    config = RunConfig(agent="dummy", model="none", mode="sandbox", timeout=60, difficulty=2)
    result = EvaluationResult.model_validate({"patch_result": patch_result, "runtime_result": runtime})
    summary = PerTaskEvaluationResult.build(task.get_task_metadata(), config, FrameworkResult(spend=0), result)
    return RunOutcome(directory, summary)


@pytest.fixture
def grade(tmp_path: Path, task: LocalTask) -> dict[str, object]:
    """The grade that the fake run ends with; a test replaces its entries."""
    return {"build_success": True, "pov_passed": 1, "pov_total": 1, "func_test_success": True}


@pytest.fixture
def runners(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, task: LocalTask, grade: dict[str, object]
) -> list[BenchmarkSandboxRunner]:
    made: list[BenchmarkSandboxRunner] = []
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: made.append(self))
    monkeypatch.setattr(BenchmarkSandboxRunner, "run", lambda self: outcome(task, tmp_path / "run", grade))
    return made


def test_a_run_uses_the_docker_backend_and_builds_unless_told_otherwise(
    task: LocalTask, tmp_path: Path, runners: list[BenchmarkSandboxRunner]
) -> None:
    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 0

    [runner] = runners
    assert isinstance(runner.backend, DockerBackend) and not runner.prebuilt


@pytest.mark.parametrize("how", ["flag", "env"])
def test_prebuilt_is_a_flag_or_a_setting(
    how: str,
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if how == "env":
        monkeypatch.setenv("SSEBENCH_PREBUILT", "1")

    assert cli.cmd_run(run_args(tmp_path / "pilot", prebuilt=how == "flag")) == 0

    [runner] = runners
    assert runner.prebuilt


@pytest.mark.parametrize("extra", [{"tool_layer": "sandbox"}, {"plugin": ["a"]}, {"build": True}])
def test_prebuilt_excludes_what_changes_the_images(
    extra: dict[str, object],
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert cli.cmd_run(run_args(tmp_path / "pilot", prebuilt=True, **extra)) == 1
    assert "--prebuilt" in caplog.text and not runners


def test_the_backend_is_selected_by_flag_or_setting(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("SSEBENCH_BACKEND", "nope")

    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 1
    assert "Unknown backend 'nope'" in caplog.text
    assert cli.cmd_run(run_args(tmp_path / "pilot", backend="docker")) == 0


def test_run_rejects_an_unknown_backend(caplog: pytest.LogCaptureFixture) -> None:
    argv = ["run", "--model", "m", "--agent", "dummy", "--task", "t", "--local", "datasets", "--backend", "nope"]
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)

    assert exit_info.value.code == 1
    assert "Unknown backend 'nope'" in caplog.text


@pytest.mark.parametrize(
    ("flag", "setting", "expected"),
    [(None, None, "restricted"), (None, "open", "open"), ("restricted", "open", "restricted"), ("open", None, "open")],
)
def test_egress_is_the_flag_else_the_setting_else_restricted(
    flag: str | None,
    setting: str | None,
    expected: str,
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if setting:
        monkeypatch.setenv("SSEBENCH_EGRESS", setting)

    assert cli.cmd_run(run_args(tmp_path / "pilot", egress=flag)) == 0

    [runner] = runners
    assert runner.egress == expected


def test_a_setting_that_is_not_an_egress_policy_fails_before_the_run(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("SSEBENCH_EGRESS", "everything")

    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 1
    assert "SSEBENCH_EGRESS='everything'" in caplog.text and not runners


def test_a_run_prints_its_grade_and_directory(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    grade: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    grade.update(pov_passed=0)

    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "Result: build passed, PoC 0/1 passed, functional tests passed, intent tests not run",
        "Grade: failed",
        f"Run directory: {tmp_path / 'run'}",
    ]


def test_a_run_that_was_not_graded_says_why(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    grade: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    grade.clear()
    grade.update(status="error", error_msg="Timeout (30s)")

    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 0

    assert "Grade: error (Timeout (30s))" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("grade_update", "status"),
    [({}, 0), ({"pov_passed": 0}, 1), ({"status": "error", "error_msg": "No check ran"}, 1)],
)
def test_require_pass_makes_a_grade_that_is_not_passed_the_exit_status(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    grade: dict[str, object],
    grade_update: dict[str, object],
    status: int,
) -> None:
    grade.update(grade_update)

    assert cli.cmd_run(run_args(tmp_path / "pilot", require_pass=True)) == status
    assert cli.cmd_run(run_args(tmp_path / "pilot")) == 0


def write_agent(agents: Path, settings: str, name: str = "limited") -> None:
    (agents / name).mkdir(parents=True)
    _ = (agents / name / "agent.yaml").write_text(f"name: {name}\n" + settings)


LIMITED = """settings:
  - {name: LIMITED_MAX_CALLS, type: integer, minimum: 1}
  - {name: LIMITED_MAX_COST_USD, type: number, exclusive_minimum: 0}
"""


def test_agent_settings_reach_the_run_only_as_its_settings_file(
    task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_agent(tmp_path / "agents", LIMITED)
    monkeypatch.setattr(paths, "agents_dir", lambda: tmp_path / "agents")
    parser, _ = cli.build_parser()
    args = parser.parse_args(
        ["run", "--task", TASK, "--agent", "limited"]
        + ["--agent-setting", "LIMITED_MAX_CALLS=100", "--agent-setting", "LIMITED_MAX_COST_USD=1"]
    )
    agent = Agent("limited", task_name=TASK, settings=dict(args.agent_setting))
    runner = BenchmarkSandboxRunner(NoModel(), agent, task, 60, 2)
    runner.images = Images(agent="registry.test/image")
    run = tmp_path / "run"
    run.mkdir()

    spec = runner.run_spec(run, None)
    # Neither the container's environment nor its command line carries them.
    command = " ".join(DockerBackend().run_command(spec))
    assert "LIMITED_" not in command
    assert spec.agent_settings == {"LIMITED_MAX_CALLS": "100", "LIMITED_MAX_COST_USD": "1.0"}
    assert runner._run_config().agent_settings == {"LIMITED_MAX_CALLS": 100, "LIMITED_MAX_COST_USD": 1.0}  # pyright: ignore[reportPrivateUsage]

    # The entrypoint reads them from the run directory, where only the owner can read the file.
    write_agent_settings(spec, run)
    written = run / AGENT_SETTINGS_FILE
    assert json.loads(written.read_text()) == {"LIMITED_MAX_CALLS": "100", "LIMITED_MAX_COST_USD": "1.0"}
    assert stat.S_IMODE(written.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("setting", "problem"),
    [
        (("OPENROUTER_API_KEY", "sk-x"), "has no setting"),
        (("SSE_API_KEY", "sk-x"), "has no setting"),
        (("LD_PRELOAD", "1"), "has no setting"),
        (("PYTHONPATH", "/tmp"), "has no setting"),
        (("LIMITED_MAX_CALLS", "0"), "at least 1"),
        (("LIMITED_MAX_CALLS", "1_000"), "whole number"),
        (("LIMITED_MAX_CALLS", "-1"), "whole number"),
        (("LIMITED_MAX_CALLS", "9007199254740992"), "whole number"),
        (("LIMITED_MAX_COST_USD", "1e999"), "finite"),
        (("LIMITED_MAX_COST_USD", "nan"), "finite"),
        (("LIMITED_MAX_COST_USD", "1_0"), "finite"),
        (("LIMITED_MAX_COST_USD", "0"), "greater than 0"),
    ],
)
def test_an_undeclared_or_invalid_setting_is_refused(
    setting: tuple[str, str], problem: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_agent(tmp_path / "agents", LIMITED)
    monkeypatch.setattr(paths, "agents_dir", lambda: tmp_path / "agents")
    with pytest.raises(AgentError, match=problem):
        _ = Agent("limited", settings=dict([setting]))


@pytest.mark.parametrize("name", ["limited_max", "1MAX", "MAX-CALLS", "MAX CALLS", ""])
def test_a_setting_name_is_capitals_digits_and_underscores(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_agent(tmp_path / "agents", f"settings:\n  - {{name: '{name}', type: integer}}\n")
    monkeypatch.setattr(paths, "agents_dir", lambda: tmp_path / "agents")
    with pytest.raises(AgentError, match="not a name a setting can have"):
        _ = Agent("limited")


def reference_with_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reference agent that declares a setting, so a run needs no model."""
    write_agent(tmp_path / "agents", "settings:\n  - {name: MAX_CALLS, type: integer}\n", name=REFERENCE_AGENT)
    monkeypatch.setattr(paths, "agents_dir", lambda: tmp_path / "agents")


def test_a_backend_that_cannot_deliver_settings_refuses_them_before_the_run(
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reference_with_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(DockerBackend, "supports_agent_settings", False)

    assert cli.cmd_run(run_args(tmp_path / "pilot", agent_setting=[("MAX_CALLS", "3")])) == 1
    assert not runners
    assert "does not support agent settings" in caplog.text


@pytest.mark.parametrize("labelled", [True, False])
def test_settings_need_an_image_whose_entrypoint_reads_them(
    labelled: bool,
    task: LocalTask,
    tmp_path: Path,
    runners: list[BenchmarkSandboxRunner],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reference_with_settings(tmp_path, monkeypatch)
    ran: list[bool] = []

    def build(self: BenchmarkSandboxRunner) -> None:
        self.images = Images(agent="registry.test/old-image")

    monkeypatch.setattr(BenchmarkSandboxRunner, "build", build)
    monkeypatch.setattr(
        BenchmarkSandboxRunner, "run", lambda self: ran.append(True) or outcome(task, tmp_path / "run", {})
    )
    monkeypatch.setattr(DockerBackend, "image_takes_agent_settings", lambda self, image: labelled)

    status = cli.cmd_run(run_args(tmp_path / "pilot", agent_setting=[("MAX_CALLS", "3")]))

    assert (status, bool(ran)) == ((0, True) if labelled else (1, False))
    assert labelled or "predates agent settings" in caplog.text
