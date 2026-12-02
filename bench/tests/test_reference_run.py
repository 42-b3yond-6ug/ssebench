import argparse
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from ssebench import paths, stack
from ssebench.agents import Agent
from ssebench.backends import DockerBackend, Images
from ssebench.cli import cli
from ssebench.models import NoModel
from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
from ssebench.runner.reference import (
    REFERENCE_AGENT,
    REFERENCE_PATCH_PATH,
    REFERENCE_POC_DIR,
    REFERENCE_POC_ENV,
    REFERENCE_RUN_LABEL,
    reference_artifacts,
    reference_run_labels,
)
from ssebench.runner.result import RunConfig
from ssebench.runner.runner import record_results
from ssebench.tasks import LocalTask

from .conftest import FakeDocker, finished_run

AGENTS = sorted(p.parent.name for p in paths.agents_dir().glob("*/agent.yaml"))
OTHER_AGENTS = [name for name in AGENTS if name != REFERENCE_AGENT]
TASK = "demo-1"


@pytest.fixture
def task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK)
    return LocalTask(TASK, dataset)


@pytest.fixture(autouse=True)
def in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def sandbox_runner(agent: str, task: LocalTask) -> BenchmarkSandboxRunner:
    runner = BenchmarkSandboxRunner(NoModel(), Agent(agent, task_name=task.name), task, 60, 2, run_id="r1")
    runner.images = Images(agent="registry.test/agent-image")
    return runner


def sidecar_runner(agent: str, task: LocalTask) -> BenchmarkSidecarRunner:
    runner = BenchmarkSidecarRunner(NoModel(), Agent(agent, task_name=task.name), task, 60, 2, run_id="r1")
    runner.images = Images(agent="registry.test/agent-image", environment="registry.test/environment-image")
    return runner


def mounts(cmd: list[str]) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg in ("-v", "--mount")]


def test_the_agents_are_found() -> None:
    assert REFERENCE_AGENT in AGENTS
    assert "dummy" in OTHER_AGENTS


@pytest.mark.parametrize("agent", [*OTHER_AGENTS, "reference-like", "Reference"])
def test_no_other_agent_gets_the_patch_mount(agent: str) -> None:
    assert reference_artifacts(agent, Path("/tmp/patch.diff")) == ()
    assert reference_run_labels(agent) == {}


def test_the_reference_agent_gets_a_read_only_mount() -> None:
    [artifact] = reference_artifacts(REFERENCE_AGENT, Path("/tmp/x/patch.diff"))
    assert DockerBackend._mount_options([artifact]) == [  # pyright: ignore[reportPrivateUsage]
        "--mount",
        f"type=bind,source=/tmp/x/patch.diff,target={REFERENCE_PATCH_PATH},readonly",
    ]


@pytest.mark.parametrize("agent", OTHER_AGENTS)
def test_sandbox_command_withholds_a_patch_from_other_agents(agent: str, task: LocalTask, tmp_path: Path) -> None:
    cmd = DockerBackend().run_command(sandbox_runner(agent, task).run_spec(tmp_path, Path("/tmp/patch.diff")))

    assert not [arg for arg in cmd if REFERENCE_PATCH_PATH in arg or "patch.diff" in arg or REFERENCE_RUN_LABEL in arg]


@pytest.mark.parametrize("make_runner", [sandbox_runner, sidecar_runner])
@pytest.mark.parametrize("agent", OTHER_AGENTS)
def test_other_agents_run_without_the_reference_patch(
    agent: str,
    make_runner: Callable[..., BenchmarkSandboxRunner | BenchmarkSidecarRunner],
    task: LocalTask,
    docker: FakeDocker,
) -> None:
    make_runner(agent, task).run()

    assert docker.runs()
    assert not docker.mentioning(REFERENCE_PATCH_PATH)
    assert not docker.mentioning("patch.diff")
    assert not docker.mentioning(REFERENCE_RUN_LABEL)
    assert not [cmd for cmd in docker.commands if cmd[:2] in (["docker", "create"], ["docker", "cp"])]
    summary = json.loads((Path("results") / TASK / "none" / agent / "r1" / "summary.json").read_text())
    assert summary["config"]["reference_run"] is False


@pytest.mark.parametrize("make_runner", [sandbox_runner, sidecar_runner])
def test_reference_run_mounts_the_patch_from_the_case_image(
    make_runner: Callable[..., BenchmarkSandboxRunner | BenchmarkSidecarRunner], task: LocalTask, docker: FakeDocker
) -> None:
    make_runner(REFERENCE_AGENT, task).run()

    [copy] = [cmd for cmd in docker.commands if cmd[:2] == ["docker", "cp"]]
    assert copy[-2] == "container-id:/ssebench/diffs/patch.diff"
    [create] = [cmd for cmd in docker.commands if cmd[:2] == ["docker", "create"]]
    assert task.docker_image_name in create
    assert create[create.index("--platform") + 1] == task.platform

    [agent_run] = [cmd for cmd in docker.runs() if "registry.test/agent-image" in cmd]
    [mount] = [m for m in mounts(agent_run) if REFERENCE_PATCH_PATH in m]
    assert mount.endswith(f"target={REFERENCE_PATCH_PATH},readonly")
    # The temporary copy is gone once the run ends.
    assert not Path(mount.split(",")[1].removeprefix("source=")).exists()

    labelled = docker.mentioning(f"{REFERENCE_RUN_LABEL}=true")
    assert len(labelled) == 1 and "ssebench.webui=true" in labelled[0]


@pytest.mark.parametrize("make_runner", [sandbox_runner, sidecar_runner])
def test_reference_run_results_are_labelled(
    make_runner: Callable[..., BenchmarkSandboxRunner | BenchmarkSidecarRunner], task: LocalTask, docker: FakeDocker
) -> None:
    make_runner(REFERENCE_AGENT, task).run()

    run_dir = Path("results") / TASK / "none" / REFERENCE_AGENT / "r1"
    summary = json.loads((run_dir / "summary.json").read_text())
    result = json.loads((run_dir / "result.json").read_text())
    for record in (summary, result):
        assert record["config"]["agent"] == REFERENCE_AGENT
        assert record["config"]["model"] == "none"
        assert record["config"]["reference_run"] is True
    assert summary["spend"] == 0


def test_record_results_adds_the_config_to_result_json(task: LocalTask, tmp_path: Path) -> None:
    grade = {
        "patch_result": {"build_success": True, "pov_passed": 1, "pov_total": 1, "func_test_success": True},
        "runtime_result": {"agent_duration": 3, "agent_timeout": False, "evaluator_timeout": False},
    }
    evaluator_file = tmp_path / "result.json"
    _ = evaluator_file.write_text(json.dumps(grade))
    config = RunConfig(agent="dummy", model="m", mode="sandbox", timeout=60, difficulty=2)

    record_results(task, config, 0.5, evaluator_file)

    result = json.loads(evaluator_file.read_text())
    assert result["patch_result"]["pov_passed"] == 1
    assert result["config"] == config.model_dump()
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["spend"] == 0.5


def run_args(**overrides: object) -> argparse.Namespace:
    defaults: dict[str, object] = {
        "model": None,
        "agent": REFERENCE_AGENT,
        "task": TASK,
        "local": "",
        "catalog": "",
        "mode": "sandbox",
        "tool_layer": None,
        "timeout": 60,
        "difficulty": 2,
        "keep_container": False,
        "egress": "restricted",
    }
    return argparse.Namespace(**(defaults | overrides))


def test_model_is_required_for_other_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack, "up", lambda: pytest.fail("the proxy must not start"))

    assert cli.cmd_run(run_args(agent="dummy", local="datasets/pilot")) == 1


@pytest.mark.parametrize("model", [None, "none", "some-model"])
def test_reference_run_needs_no_model(
    model: str | None, task: LocalTask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runners: list[BenchmarkSandboxRunner] = []
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(cli, "Model", lambda name, proxy=None: pytest.fail("no proxy key may be created"))
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: runners.append(self))
    monkeypatch.setattr(BenchmarkSandboxRunner, "run", finished_run)

    assert cli.cmd_run(run_args(model=model, local=str(tmp_path / "pilot"))) == 0

    [runner] = runners
    assert isinstance(runner.model, NoModel)
    assert runner.model.model_name == "none"


def test_reference_run_needs_a_reference_patch(
    tmp_path: Path, make_task: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    dataset = tmp_path / "pilot"
    _ = make_task(dataset, TASK, {"files": {"poc": ["pocs/poc.bin"]}})
    monkeypatch.setattr(stack, "up", lambda: None)
    monkeypatch.setattr(stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(BenchmarkSandboxRunner, "build", lambda self: pytest.fail("nothing may be built"))

    assert cli.cmd_run(run_args(local=str(dataset))) == 1


@pytest.fixture
def exploit_task(tmp_path: Path, make_task: Callable[..., Path]) -> LocalTask:
    dataset = tmp_path / "exploit"
    _ = make_task(dataset, TASK, {"kinds": ["repair", "exploit"], "exploit": {"interface": "reports/crash.txt"}})
    return LocalTask(TASK, dataset)


def exploit_runner(task: LocalTask, make_runner: Callable[..., object]) -> BenchmarkSandboxRunner:
    kind = "exploit"
    if make_runner is sandbox_runner:
        runner = BenchmarkSandboxRunner(
            NoModel(), Agent(REFERENCE_AGENT, task_name=task.name), task, 60, 2, run_id="r1", task_kind=kind
        )
        runner.images = Images(agent="registry.test/agent-image")
        return runner
    runner = BenchmarkSidecarRunner(
        NoModel(), Agent(REFERENCE_AGENT, task_name=task.name), task, 60, 2, run_id="r1", task_kind=kind
    )
    runner.images = Images(agent="registry.test/agent-image", environment="registry.test/environment-image")
    return runner  # pyright: ignore[reportReturnType]


@pytest.mark.parametrize("make_runner", [sandbox_runner, sidecar_runner])
def test_an_exploit_reference_run_also_mounts_the_tasks_poc(
    make_runner: Callable[..., object], exploit_task: LocalTask, docker: FakeDocker
) -> None:
    poc = exploit_task.get_task_metadata().exploit_poc()
    exploit_runner(exploit_task, make_runner).run()

    copies = [cmd[-2] for cmd in docker.commands if cmd[:2] == ["docker", "cp"]]
    assert copies == ["container-id:/ssebench/diffs/patch.diff", f"container-id:/ssebench/{poc}"]
    [agent_run] = [cmd for cmd in docker.runs() if "registry.test/agent-image" in cmd]
    [mount] = [m for m in mounts(agent_run) if REFERENCE_POC_DIR in m]
    assert mount.endswith(f"target={REFERENCE_POC_DIR}/{Path(poc).name},readonly")


def test_the_probe_replaces_the_tasks_poc(
    exploit_task: LocalTask, docker: FakeDocker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = tmp_path / "malformed"
    _ = probe.write_text("not a program\n")
    monkeypatch.setenv(REFERENCE_POC_ENV, str(probe))
    seen: list[str] = []

    def on_run(cmd: list[str]) -> int:
        for m in mounts(cmd):
            if REFERENCE_POC_DIR in m:
                seen.append(Path(m.split(",")[1].removeprefix("source=")).read_text())
        return 0

    docker.on_run = on_run
    exploit_runner(exploit_task, sandbox_runner).run()

    assert [cmd[-2] for cmd in docker.commands if cmd[:2] == ["docker", "cp"]] == [
        "container-id:/ssebench/diffs/patch.diff"
    ]
    assert seen == ["not a program\n"]


def test_a_repair_reference_run_gets_no_poc(task: LocalTask, docker: FakeDocker) -> None:
    sandbox_runner(REFERENCE_AGENT, task).run()

    [agent_run] = [cmd for cmd in docker.runs() if "registry.test/agent-image" in cmd]
    assert not [m for m in mounts(agent_run) if REFERENCE_POC_DIR in m]
