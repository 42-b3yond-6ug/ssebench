"""What the host side of a Docker run must never do: put the run on the open network unasked, leave a sidecar pair or
the judge's key behind, hand the proxy's master key to a container, or get a key for more than its own model."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from ssebench import run_networks
from ssebench.agents import Agent
from ssebench.backends import Images
from ssebench.models import Model
from ssebench.models.model import RUN_ROUTES
from ssebench.runner import BenchmarkSandboxRunner, BenchmarkSidecarRunner
from ssebench.runner.judge import JUDGE_ROUTES, Judge
from ssebench.tasks import LocalTask

from .conftest import FakeDocker, FakePopen

DATASET = Path(__file__).resolve().parents[2] / "tests" / "datasets" / "example"
KEYS = {"agent-model": "sk-of-the-run", "judge-model": "sk-of-the-judge"}
MASTER_KEY = "sk-master"

type Runner = BenchmarkSandboxRunner | BenchmarkSidecarRunner

both_modes = pytest.mark.parametrize("mode", [BenchmarkSandboxRunner, BenchmarkSidecarRunner])


@pytest.fixture(autouse=True)
def proxied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """An empty working directory and a proxy that gives each model a key; the requests the proxy was sent."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LITELLM_MASTER_KEY", MASTER_KEY)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "mine")
    sent: list[httpx.Request] = []
    keys = iter(KEYS.values())  # the run asks for its own key first, then for the judge's

    def proxy(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.method == "POST":
            routes = json.loads(request.content).get("allowed_routes")
            key = {"key": next(keys), "allowed_routes": routes} if request.url.path == "/key/generate" else {}
            return httpx.Response(200, json={"user_id": "u", **key}, request=request)
        body = {"data": [{"id": model} for model in KEYS], "user_id": "u", "user_info": {"spend": 0.1}}
        return httpx.Response(200, json=body, request=request)

    real_client = httpx.Client
    monkeypatch.setattr(
        "ssebench.models.model.httpx.Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(proxy), **kwargs),
    )
    return sent


def judged_run(mode: type[Runner], **options: object) -> Runner:
    """A detect run with a judge: the kind of run that holds the most secrets."""
    task = LocalTask("gjson-196-bf4efcb-example", DATASET)
    runner = mode(
        Model("agent-model"),
        Agent("dummy", task_name=task.name),
        task,
        60,
        2,
        run_id="r1",
        task_kind="detect",
        detect_grader="judge",
        judge=Judge("judge-model", 0.5),
        **options,  # pyright: ignore[reportArgumentType]
    )
    runner.images = Images(agent="registry.test/agent", environment="registry.test/environment")
    return runner


def values(cmd: list[str], *options: str) -> list[str]:
    return [cmd[i + 1] for i, arg in enumerate(cmd) if arg in options]


def files_with(text: str, directory: Path) -> list[str]:
    return [p.name for p in directory.rglob("*") if p.is_file() and text.encode() in p.read_bytes()]


def docker_is_missing(cmd: list[str], **kwargs: object) -> FakePopen:
    raise FileNotFoundError("docker")


@both_modes
@pytest.mark.parametrize(
    ("options", "egress"),
    [({}, "restricted"), ({"egress": "restricted"}, "restricted"), ({"egress": "open"}, "open")],
)
def test_a_run_joins_a_network_of_its_own_which_is_open_only_when_asked_to(
    options: dict[str, object],
    egress: str,
    mode: type[Runner],
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(run_networks, "create", lambda *args: calls.append(("create", *args)))
    monkeypatch.setattr(run_networks, "remove", lambda *args: calls.append(("remove", *args)))
    _ = judged_run(mode, **options).run()

    [(_, network, asked_for), *removed] = calls
    assert asked_for == egress and removed == [("remove", [network])]
    assert len(docker.runs()) == (1 if mode is BenchmarkSandboxRunner else 2)
    for cmd in docker.runs():
        assert values(cmd, "--network", "--net") == [network]
    assert not docker.mentioning("--network=") and not docker.mentioning("--net=")


@pytest.mark.parametrize("starts", [True, False])
def test_the_sidecar_pair_is_removed_however_the_run_ends(
    starts: bool, docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = judged_run(BenchmarkSidecarRunner)
    if starts:
        _ = runner.run()
    else:
        monkeypatch.setattr(subprocess, "Popen", docker_is_missing)
        with pytest.raises(FileNotFoundError):
            _ = runner.run()

    [name] = [name for cmd in docker.runs() for name in values(cmd, "--name")]
    volumes = [cmd[-1] for cmd in docker.commands if cmd[:3] == ["docker", "volume", "create"]]
    assert volumes
    assert docker.commands[-2:] == [["docker", "rm", "--force", name], ["docker", "volume", "rm", *volumes]]


def exits_before_its_entrypoint(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch) -> None:
    docker.on_run = lambda cmd: 125


def has_no_docker_client(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "Popen", docker_is_missing)


def has_no_environment(docker: FakeDocker, monkeypatch: pytest.MonkeyPatch) -> None:
    docker.failing = lambda cmd: cmd[:3] == ["docker", "run", "--detach"]


@pytest.mark.parametrize(
    ("mode", "fails"),
    [
        (BenchmarkSandboxRunner, exits_before_its_entrypoint),
        (BenchmarkSandboxRunner, has_no_docker_client),
        (BenchmarkSidecarRunner, has_no_environment),
    ],
)
def test_the_judges_key_is_gone_after_a_failed_start(
    mode: type[Runner],
    fails: Callable[[FakeDocker, pytest.MonkeyPatch], None],
    docker: FakeDocker,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = judged_run(mode)
    fails(docker, monkeypatch)
    written: list[str] = []
    start = runner.backend.start

    def watched(spec: object) -> object:
        try:
            return start(spec)  # pyright: ignore[reportArgumentType]
        finally:
            written.extend(files_with("sk-of-the-judge", tmp_path))

    monkeypatch.setattr(runner.backend, "start", watched)

    try:
        _ = runner.run()
    except FileNotFoundError:
        pass

    assert written == ["judge-settings.json"]  # the entrypoint, which deletes it, never ran
    assert files_with("sk-of-the-judge", tmp_path) == []


@both_modes
def test_no_container_gets_the_proxys_master_key(
    mode: type[Runner], docker: FakeDocker, tmp_path: Path, proxied: list[httpx.Request]
) -> None:
    mounted: list[str] = []

    def on_run(cmd: list[str]) -> int:
        mounted.extend(files_with(MASTER_KEY, tmp_path))
        return 0

    docker.on_run = on_run
    _ = judged_run(mode).run()

    # The run did use it, on the host.
    assert {request.headers["Authorization"] for request in proxied} == {f"Bearer {MASTER_KEY}"}
    assert mounted == []
    environment = [variable for cmd in docker.runs() for variable in values(cmd, "-e", "--env")]
    assert "SSE_API_KEY=sk-of-the-run" in environment
    # `-e NAME` and `--env-file` would take the value from this process or from .env, unseen in the command.
    assert [variable for variable in environment if "=" not in variable] == []
    for text in (MASTER_KEY, "LITELLM_MASTER_KEY", "--env-file"):
        assert docker.mentioning(text) == []


@both_modes
def test_each_key_of_a_run_is_limited_to_its_own_model_and_budget(
    mode: type[Runner], docker: FakeDocker, proxied: list[httpx.Request]
) -> None:
    _ = judged_run(mode).run()

    created = [json.loads(request.content) for request in proxied if request.url.path == "/key/generate"]
    # To the proxy, a key with no models or an empty list may use every model.
    assert created == [
        {"models": ["agent-model"], "max_budget": 10, "user_id": "u", "allowed_routes": list(RUN_ROUTES)},
        {"models": ["judge-model"], "max_budget": 0.5, "user_id": "u", "allowed_routes": list(JUDGE_ROUTES)},
    ]
