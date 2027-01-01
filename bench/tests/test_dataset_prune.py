"""`dataset verify --prune` builds under names of its own, and removes those and nothing else."""

import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from ssebench.cli import main
from ssebench.dataset import prune, verify
from ssebench.dataset.validate import TaskReport
from ssebench.pipe import IMAGE_SCOPE_ENV, REGISTRY, TASK_IMAGES

MakeTask = Callable[..., Path]
Verification = tuple[verify.Options, list[TaskReport]]
TASK = "demo-1"
EXAMPLES = Path(__file__).parents[2] / "tests" / "datasets"


class Docker:
    """The `docker` commands that pruning uses, with Docker's own rules for removing a name."""

    def __init__(self) -> None:
        self.names: dict[str, str] = {}
        self.untagged: set[str] = set()
        self.in_use: set[str] = set()
        """Images that a container uses, running or not."""
        self.containers: dict[str, str] = {}
        """Images by the container made of them."""
        self.down = False
        self.before_removal: Callable[[], None] = lambda: None
        """What another process does right before each removal of a name."""

    def images(self) -> set[str]:
        return {*self.names.values(), *self.untagged}

    def run(self, cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "docker"
        if self.down:
            return subprocess.CompletedProcess(cmd, 1, "", "Cannot connect to the Docker daemon")
        match cmd[1:]:
            case ["image", "ls", "--all", "--no-trunc", "--quiet"]:
                return subprocess.CompletedProcess(cmd, 0, "\n".join(self.images()), "")
            case ["image", "inspect", "--format", "{{.Id}}", name] if name in self.names:
                return subprocess.CompletedProcess(cmd, 0, f"{self.names[name]}\n", "")
            case ["create", "--pull", "never", "--network", "none", name, "true"]:
                container = f"container-{len(self.containers)}"
                self.containers[container] = self.names[name]
                return subprocess.CompletedProcess(cmd, 0, f"{container}\n", "")
            case ["rm", container]:
                del self.containers[container]
                return subprocess.CompletedProcess(cmd, 0, "", "")
            case ["image", "rm", "--no-prune", name]:
                self.before_removal()
                image = self.names[name]
                used = self.in_use.union(self.containers.values())
                if image in used and list(self.names.values()).count(image) == 1:
                    return subprocess.CompletedProcess(cmd, 1, "", "conflict: unable to remove repository reference")
                del self.names[name]
                return subprocess.CompletedProcess(cmd, 0, "", "")
            case ["image", "inspect", *_]:
                return subprocess.CompletedProcess(cmd, 1, "[]", "Error response from daemon: No such image")
            case _:
                raise AssertionError(f"unexpected command: {cmd}")


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> Docker:
    fake = Docker()
    monkeypatch.setattr(prune.subprocess, "run", fake.run)
    return fake


@pytest.fixture
def one_task(tmp_path: Path, make_task: MakeTask) -> Verification:
    dataset = tmp_path / "demo"
    _ = make_task(dataset, TASK)
    return verify.Options(dataset=dataset, output=tmp_path / "out", prune=True), verify.load_tasks(dataset).tasks


def usual_names(opts: verify.Options) -> list[str]:
    return prune.task_images(TASK, verify.case_image(opts.dataset, TASK), verify.AGENTS)


def fake_runs(docker: Docker, monkeypatch: pytest.MonkeyPatch, failures: list[str] | None = None) -> None:
    """Runs that build like real ones: the same images every time, under the names the options give."""

    def build(opts: verify.Options) -> None:
        docker.names |= {opts.image(name): f"sha256:{number}" for number, name in enumerate(usual_names(opts))}

    def run(opts: verify.Options, _task: TaskReport, agent: str) -> verify.RunReport:
        build(opts)
        return verify.RunReport(agent, 0, 1.0, "", image="sha256:3", failures=failures or [])

    def build_case(opts: verify.Options, _task: TaskReport) -> str:
        build(opts)
        return "sha256:3"

    monkeypatch.setattr(verify, "run_agent", run)
    monkeypatch.setattr(verify, "build_case", build_case)


def run_verify(verification: Verification, jobs: int = 2) -> tuple[verify.TaskVerdict, list[str]]:
    lines: list[str] = []
    [verdict] = verify.verify(*verification, jobs, progress=lines.append)
    return verdict, lines


@pytest.mark.parametrize("jobs", [1, 2])
def test_a_task_that_passes_leaves_no_image(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch, jobs: int
) -> None:
    fake_runs(docker, monkeypatch)
    docker.names = others = {f"{REGISTRY}/base-generic-go:1.0.0": "sha256:base", f"{REGISTRY}/case/x": "sha256:x"}
    others = dict(others)
    verdict, lines = run_verify(one_task, jobs)

    assert verdict.ok and docker.names == others and not docker.containers
    assert lines[-1].strip() == "demo-1: removed 4 image(s)"


@pytest.mark.parametrize("when", ["before", "during"])
def test_the_same_images_under_their_usual_names_stay(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """Another run of the same task, from before the call or beside it, whatever state it is in."""
    fake_runs(docker, monkeypatch)
    theirs = {name: f"sha256:{number}" for number, name in enumerate(usual_names(one_task[0]))}
    if when == "before":
        docker.names |= theirs
    else:
        run = verify.run_agent

        def beside(opts: verify.Options, task: TaskReport, agent: str) -> verify.RunReport:
            docker.names |= theirs
            return run(opts, task, agent)

        monkeypatch.setattr(verify, "run_agent", beside)
    _ = run_verify(one_task)

    assert docker.names == theirs


def test_an_untagged_image_from_before_the_call_stays(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runs(docker, monkeypatch)
    docker.untagged.add("sha256:2")
    _, lines = run_verify(one_task)

    assert list(docker.names.values()) == ["sha256:2"]
    assert "removed 3 image(s), left " in lines[-1]


@pytest.mark.parametrize("image", range(4))
def test_an_image_from_before_the_call_stays_when_its_usual_name_moves(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch, image: int
) -> None:
    """Another run builds a newer image under the usual name just before the call removes its own name."""
    fake_runs(docker, monkeypatch)
    usual = usual_names(one_task[0])[image]
    docker.names[usual] = f"sha256:{image}"

    def rebuilt() -> None:
        docker.names[usual] = "sha256:newer"

    docker.before_removal = rebuilt
    _ = run_verify(one_task)

    assert docker.images() == {f"sha256:{image}", "sha256:newer"}
    assert not docker.containers


def test_an_image_that_a_container_uses_stays_without_an_error(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runs(docker, monkeypatch)
    docker.in_use.add("sha256:3")
    verdict, lines = run_verify(one_task)

    assert verdict.ok and list(docker.names.values()) == ["sha256:3"]
    assert "removed 3 image(s), left " in lines[-1]


def test_a_task_that_fails_keeps_its_images(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runs(docker, monkeypatch, failures=["the build failed"])
    verdict, lines = run_verify(one_task)

    assert not verdict.ok and len(docker.names) == 4
    assert lines[-1].strip() == "demo-1: its images stay"


def test_a_docker_that_does_not_answer_changes_no_verdict(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runs(docker, monkeypatch)
    docker.down = True
    verdict, lines = run_verify(one_task)

    assert verdict.ok and len(docker.names) == 4
    assert "will all stay" in lines[1]


def test_without_the_option_the_names_are_the_usual_and_stay(
    docker: Docker, one_task: Verification, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_runs(docker, monkeypatch)
    docker.down = True
    opts = verify.Options(one_task[0].dataset, one_task[0].output)
    _ = run_verify((opts, one_task[1]))

    assert list(docker.names) == usual_names(opts)
    assert IMAGE_SCOPE_ENV not in opts.environment()


@pytest.mark.parametrize("argv", [[], ["--prune"]])
def test_the_command_prunes_only_when_asked(
    one_task: Verification, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    from ssebench.cli import dataset

    seen: list[verify.Options] = []
    monkeypatch.setattr(dataset.stack, "up", lambda: None)
    monkeypatch.setattr(dataset.stack, "wait_healthy", lambda: None)
    monkeypatch.setattr(dataset.verify, "verify", lambda opts, *_, **__: seen.append(opts))
    opts = one_task[0]
    with pytest.raises(SystemExit):
        main(["dataset", "verify", "--dir", str(opts.dataset), "-o", str(opts.output), *argv])

    assert [o.prune for o in seen] == [bool(argv)]


def test_it_refuses_runs_that_build_nothing(
    one_task: Verification, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SSEBENCH_PREBUILT", "1")
    with pytest.raises(SystemExit) as exit:
        main(["dataset", "verify", "--dir", str(one_task[0].dataset), "--prune"])

    assert exit.value.code == 2 and "SSEBENCH_PREBUILT" in capsys.readouterr().err


def test_every_step_of_a_verification_uses_its_names(
    docker: Docker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every `ssebench` command it starts builds under them, and it looks for no image under another."""
    dataset = EXAMPLES / "python-example"  # a task of all three kinds
    opts = verify.Options(dataset, tmp_path, prune=True)
    tasks = verify.load_tasks(dataset).tasks
    scopes: list[str | None] = []
    inspected: set[str] = set()

    def record(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "docker":
            inspected.update(cmd[5:] if cmd[1:3] == ["image", "inspect"] else [])
            return docker.run(cmd)
        scopes.append(kwargs["env"].get(IMAGE_SCOPE_ENV))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(prune.subprocess, "run", record)
    [verdict] = verify.verify(opts, tasks, 2, progress=lambda _: None)

    started = [name for name in verdict.runs if name != verify.REFERENCE_FINDING]
    assert len(started) == len(verdict.runs) - 1
    assert scopes == [opts.image_scope] * (1 + len(started))
    assert inspected == {opts.image(verify.case_image(dataset, tasks[0].id))}


def test_images_that_tasks_share_keep_their_names(one_task: Verification) -> None:
    script = (
        "import subprocess, sys; from pathlib import Path; from ssebench import stack;"
        "from ssebench.middleware import tools; from ssebench.tasks import local;"
        "subprocess.run = lambda cmd, **_: print(*cmd);"
        "print(stack.image(), tools.runtime_image());"
        "local.docker_build_case(Path(sys.argv[1]), 'case')"
    )
    opts = one_task[0]
    with_scope, without = (
        subprocess.run(
            [sys.executable, "-c", script, str(opts.dataset / TASK)],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for env in (opts.environment(), verify.Options(opts.dataset, opts.output).environment())
    )

    assert with_scope == without and f"SSEBENCH_REGISTRY={REGISTRY} " in without


@pytest.mark.parametrize(("registry", "scope"), [(REGISTRY, "mine"), ("MyHost:5000/x", ""), ("MyHost:5000/x", "mine")])
def test_a_scope_or_registry_of_the_caller_changes_nothing(
    one_task: Verification, monkeypatch: pytest.MonkeyPatch, registry: str, scope: str
) -> None:
    opts = one_task[0]
    images = "/".join(filter(None, (registry, scope)))
    usual = [name.replace(TASK_IMAGES, images) for name in usual_names(opts)]
    usual[:2] = [name.lower() for name in usual[:2]]  # as the agent images are named
    monkeypatch.setattr(prune, "REGISTRY", registry)
    monkeypatch.setattr(prune, "TASK_IMAGES", images)
    agents = f"{registry.lower()}/{opts.image_scope}/agent-"

    names = [opts.image(name) for name in usual]
    assert all(name.startswith(agents) for name in names[:2])
    assert names[2].startswith(f"{registry}/{opts.image_scope}/tool/{TASK}:")
    assert names[3] == f"{registry}/{opts.image_scope}/case/demo/{TASK}"


def test_every_call_has_names_of_its_own(one_task: Verification) -> None:
    opts = one_task[0]
    other = verify.Options(opts.dataset, opts.output, prune=True)
    mine, theirs, usual = (
        {o.image(n) for n in usual_names(opts)} for o in (opts, other, verify.Options(opts.dataset, opts.output))
    )

    assert len(mine | theirs | usual) == 12
    assert all(name.startswith(f"{REGISTRY}/verify-") for name in mine | theirs)


def test_a_run_builds_under_the_names_that_are_removed(one_task: Verification) -> None:
    """The names as a real `ssebench` process of the verification forms them, not as this one predicts."""
    opts = one_task[0]
    script = (
        "import sys; from pathlib import Path; from ssebench.agents import Agent; from ssebench.tasks import LocalTask;"
        "from ssebench.middleware.tools import sandbox_image_name; task, *agents = sys.argv[2:];"
        "print(*(Agent(a, task_name=task).image_name for a in agents), sandbox_image_name(task),"
        " LocalTask(task, Path(sys.argv[1])).docker_image_name)"
    )
    cmd = [sys.executable, "-c", script, str(opts.dataset), TASK, *verify.AGENTS]
    out = subprocess.run(cmd, env=opts.environment(), capture_output=True, text=True, check=True).stdout

    assert out.split() == [opts.image(name) for name in usual_names(opts)]
