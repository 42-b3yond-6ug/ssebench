import subprocess
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from ssebench import paths, stack
from ssebench.errors import UserError

real_run = subprocess.run

VARIABLES = ("LITELLM_MASTER_KEY", "POSTGRES_PASSWORD", "LITELLM_PORT", "COMPOSE_PROJECT_NAME")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _ = (tmp_path / "pyproject.toml").write_text("[tool.ssebench]\n")
    (tmp_path / "models").mkdir()
    _ = (tmp_path / "models" / "a.yaml").write_text("- model_name: a\n")
    (tmp_path / "images" / "litellm").mkdir(parents=True)
    _ = (tmp_path / "images" / "litellm" / "Dockerfile").write_text("FROM scratch\n")
    (tmp_path / "deploy" / "compose").mkdir(parents=True)
    _ = (tmp_path / "deploy" / "compose" / "docker-compose.yaml").write_text("services: {}\n")
    monkeypatch.setenv(paths.HOME_ENV, str(tmp_path))
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)
    return tmp_path


class Docker:
    """Records docker commands instead of running them."""

    def __init__(self, label: str | None) -> None:
        self.label = label
        self.commands: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.commands.append(cmd)
        if cmd[:3] == ["docker", "image", "inspect"]:
            if self.label is None:
                return subprocess.CompletedProcess(cmd, 1, "", "No such image")
            return subprocess.CompletedProcess(cmd, 0, f"{self.label}\n", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    def builds(self) -> list[list[str]]:
        return [cmd for cmd in self.commands if cmd[:3] == ["docker", "buildx", "build"]]

    def compose(self) -> list[list[str]]:
        return [cmd for cmd in self.commands if cmd[:2] == ["docker", "compose"]]


def test_config_hash_follows_models(home: Path) -> None:
    before = stack.config_hash()
    _ = (home / "models" / "b.yml").write_text("- model_name: b\n")
    after_new_file = stack.config_hash()
    _ = (home / "models" / "b.yml").write_text("- model_name: c\n")

    assert len({before, after_new_file, stack.config_hash()}) == 3


def test_config_hash_ignores_other_files(home: Path) -> None:
    before = stack.config_hash()
    _ = (home / "models" / "README.md").write_text("notes\n")

    assert stack.config_hash() == before


@pytest.mark.parametrize("label", [None, ""])
def test_build_when_missing_or_stale(home: Path, monkeypatch: pytest.MonkeyPatch, label: str | None) -> None:
    docker = Docker(label)
    monkeypatch.setattr(subprocess, "run", docker)

    assert stack.build(stack.config_hash())
    [build] = docker.builds()
    assert f"{stack.CONFIG_LABEL}={stack.config_hash()}" in build
    assert build[build.index("--tag") + 1] == stack.image()


def test_no_build_when_current(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker(stack.config_hash())
    monkeypatch.setattr(subprocess, "run", docker)

    assert not stack.build(stack.config_hash())
    assert docker.builds() == []
    assert stack.build(stack.config_hash(), force=True)


def test_up_rebuilds_after_a_model_change(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _ = (home / ".env").write_text("LITELLM_MASTER_KEY=sk-test\nPOSTGRES_PASSWORD=pw\nCOMPOSE_PROJECT_NAME=mine\n")
    docker = Docker(stack.config_hash())
    _ = (home / "models" / "a.yaml").write_text("- model_name: changed\n")
    monkeypatch.setattr(subprocess, "run", docker)

    with caplog.at_level("INFO"):
        stack.up()

    assert len(docker.builds()) == 1
    assert "models/ changed" in caplog.text
    [up] = docker.compose()
    assert up[up.index("--project-name") + 1] == "mine"
    assert up[-2:] == ["up", "--detach"]


def test_one_up_at_a_time(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (home / ".env").write_text("LITELLM_MASTER_KEY=sk-test\nPOSTGRES_PASSWORD=pw\n")
    monkeypatch.setattr(stack.tempfile, "tempdir", str(home))
    docker = Docker(stack.config_hash())
    running: list[int] = []
    most: list[int] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "compose"]:
            running.append(1)
            most.append(len(running))
            time.sleep(0.05)
            _ = running.pop()
        return docker(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    launches = [threading.Thread(target=stack.up) for _ in range(3)]
    for launch in launches:
        launch.start()
    for launch in launches:
        launch.join()

    assert most == [1, 1, 1]


class RunningStack(Docker):
    """A running proxy of the current models/, and the runs that `docker ps` lists at each poll."""

    def __init__(self, polls: list[str]) -> None:
        super().__init__(stack.config_hash())
        self.polls = polls
        self.config = "as-started"
        self.image_id = "sha256:as-started"

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        out = None
        if cmd[:2] == ["docker", "ps"]:
            out = self.polls.pop(0) if any(arg.startswith("network=") for arg in cmd) else "id-litellm running\n"
        elif cmd[:3] == ["docker", "container", "inspect"]:
            out = "sha256:as-started" if "{{.Image}}" in cmd else "as-started"
        elif cmd[:3] == ["docker", "image", "inspect"] and "{{.Id}}" in cmd:
            out = self.image_id
        elif "--hash" in cmd:
            out = f"litellm {self.config}\nlitellm_db as-started\n"
        if out is None:
            return super().__call__(cmd, **kwargs)
        self.commands.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, out, "")


WORKING = "run-1\tdemo-1\tsome-model\t\t/nowhere\n"


@pytest.fixture
def running(home: Path, monkeypatch: pytest.MonkeyPatch) -> RunningStack:
    _ = (home / ".env").write_text("LITELLM_MASTER_KEY=sk-test\nPOSTGRES_PASSWORD=pw\n")
    docker = RunningStack([WORKING, WORKING, ""])
    monkeypatch.setattr(subprocess, "run", docker)
    monkeypatch.setattr(stack.tempfile, "tempdir", str(home))
    monkeypatch.setattr(stack.time, "sleep", lambda _seconds: docker.commands.append(["docker", "compose", "sleep"]))
    return docker


@pytest.mark.parametrize("changed", ["models", "env", "image"])
def test_up_waits_for_the_runs_that_a_restart_would_break(
    home: Path, running: RunningStack, caplog: pytest.LogCaptureFixture, changed: str
) -> None:
    if changed == "models":
        _ = (home / "models" / "a.yaml").write_text("- model_name: changed\n")
    elif changed == "env":
        running.config = "changed"
    else:
        running.image_id = "sha256:changed"

    stack.up()

    done = [cmd[-1] for cmd in running.compose() if "--hash" not in cmd]
    assert done == ["sleep", "sleep", "--detach"]
    assert len(running.builds()) == (1 if changed == "models" else 0)
    [warning] = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert "demo-1 (run run-1)" in warning
    assert "ssebench proxy up --force" in warning
    assert "ssebench runs stop" in warning


def test_up_does_not_wait_when_the_proxy_stays(running: RunningStack) -> None:
    stack.up()

    assert [cmd[-1] for cmd in running.compose() if "--hash" not in cmd] == ["--detach"]


def test_up_restarts_at_once_when_forced(home: Path, running: RunningStack) -> None:
    _ = (home / "models" / "a.yaml").write_text("- model_name: changed\n")

    stack.up(force=True)

    assert [cmd[-1] for cmd in running.compose()] == ["--detach"]
    assert len(running.builds()) == 1


def test_runs_that_no_longer_need_the_proxy_are_not_waited_for(tmp_path: Path, running: RunningStack) -> None:
    graded, working = tmp_path / "graded", tmp_path / "working"
    for directory, grade in ((graded, "{}"), (working, "")):
        directory.mkdir()
        _ = (directory / "result.json").write_text(grade)
    running.polls = [
        f"kept\tdemo-1\tm\t\t{graded}\nbusy\tdemo-2\tm\t\t{working}\nreference\tdemo-3\tnone\t\t{working}\n"
        f"judged\tdemo-4\tnone\tjudge-model\t{working}\n"
    ]

    assert stack.runs_in_progress() == ["demo-2 (run busy)", "demo-4 (run judged)"]


def test_compose_says_itself_what_is_wrong_with_the_settings(
    home: Path, running: RunningStack, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    run = subprocess.run

    def docker(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--hash" in cmd:
            return real_run(["sh", "-c", "echo invalid IP address: nonsense >&2; exit 1"], **kwargs)
        return run(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", docker)

    with pytest.raises(subprocess.CalledProcessError):
        stack.up()

    assert "invalid IP address: nonsense" in capfd.readouterr().err


def test_up_needs_the_secrets(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Docker(None)
    monkeypatch.setattr(subprocess, "run", docker)
    _ = (home / ".env").write_text("LITELLM_MASTER_KEY=\nPOSTGRES_PASSWORD=\n")  # as .env.example has them

    with pytest.raises(stack.settings.SettingError, match="just setup"):
        stack.up()
    # A backend with a proxy of its own reads the key without starting the stack.
    with pytest.raises(stack.settings.SettingError, match="just setup"):
        _ = stack.settings.litellm_master_key()
    assert docker.commands == []


def test_names_follow_the_project_and_port(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert stack.network() == "ssebench_default"
    assert stack.health_url() == "http://localhost:4000/health/liveliness"

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    monkeypatch.setenv("LITELLM_PORT", "4100")

    assert stack.network() == "other_default"
    assert stack.host_url() == "http://localhost:4100"
    assert stack.service_url() == "http://litellm:4000"


def test_run_network_follows_the_egress_policy(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert stack.run_network() == "ssebench_agents"
    assert stack.run_network("restricted") == "ssebench_agents"
    assert stack.run_network("open") == "ssebench_default"

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "other")
    assert stack.run_network() == "other_agents"

    with pytest.raises(ValueError, match="egress"):
        _ = stack.run_network("anything")


def test_compose_keeps_agents_off_the_internet() -> None:
    compose = yaml.safe_load(paths.compose_file().read_text())
    assert compose["networks"]["agents"]["internal"] is True
    # The proxy must be on both: the internal network for agents, the default one for providers.
    assert set(compose["services"]["litellm"]["networks"]) == {"default", "agents"}


def test_compose_env_carries_dotenv_and_settings(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (home / ".env").write_text("POSTGRES_PASSWORD=from-file\nLITELLM_PORT=4200\n")
    monkeypatch.setenv("POSTGRES_PASSWORD", "from-env")

    env = stack.compose_env()

    assert env["POSTGRES_PASSWORD"] == "from-env"
    assert env["LITELLM_PORT"] == "4200"
    assert env["SSEBENCH_REGISTRY"] == stack.REGISTRY


def test_compose_file_is_project_scoped() -> None:
    compose = yaml.safe_load(paths.compose_file().read_text())

    for service in compose["services"].values():
        assert "container_name" not in service
    for section in ("volumes", "networks"):
        assert all(not isinstance(v, dict) or "name" not in v for v in (compose.get(section) or {}).values())


def test_image_matches_the_compose_file() -> None:
    compose = yaml.safe_load(paths.compose_file().read_text())
    image = compose["services"]["litellm"]["image"].replace("${SSEBENCH_REGISTRY:-ghcr.io/42-b3yond-6ug/ssebench}", "")

    assert stack.image() == f"{stack.REGISTRY}{image}"


def test_compose_publishes_the_proxy_on_loopback_unless_told_otherwise() -> None:
    service = yaml.safe_load(paths.compose_file().read_text())["services"]["litellm"]

    assert service["ports"] == ["${LITELLM_BIND:-127.0.0.1}:${LITELLM_PORT:-4000}:4000"]


def test_compose_restarts_a_proxy_that_crashes() -> None:
    service = yaml.safe_load(paths.compose_file().read_text())["services"]["litellm"]

    assert service["restart"] == "on-failure:5"


def test_compose_healthcheck_uses_a_tool_the_image_has() -> None:
    check = yaml.safe_load(paths.compose_file().read_text())["services"]["litellm"]["healthcheck"]["test"]

    assert check[:2] == ["CMD", "python3"]
    assert "wget" not in " ".join(check) and "curl" not in " ".join(check)
    assert "/health/liveliness" in check[-1]


def test_the_published_proxy_image_carries_the_config_label() -> None:
    workflow = (paths.home() / ".github" / "workflows" / "images.yml").read_text()

    assert f'.labels = "{stack.CONFIG_LABEL}=" + $litellm' in workflow


class Containers:
    """Answers `docker ps`, `docker logs` and, from `restarts`, `docker inspect` for the stack's services."""

    def __init__(self, states: dict[str, str], logs: dict[str, str], restarts: list[int] | None = None) -> None:
        self.restarts = restarts or []
        self.states = states
        self.logs = logs
        self.commands: list[list[str]] = []

    def __call__(self, cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        self.commands.append(cmd)
        if cmd[:2] == ["docker", "ps"]:
            service = next(a.split("=", 2)[2] for a in cmd if a.startswith("label=com.docker.compose.service="))
            state = self.states.get(service)
            return subprocess.CompletedProcess(cmd, 0, f"id-{service} {state}\n" if state else "", "")
        if cmd[:2] == ["docker", "logs"]:
            return subprocess.CompletedProcess(cmd, 0, "", self.logs[cmd[-1].removeprefix("id-")])
        if cmd[:2] == ["docker", "inspect"] and self.restarts:
            return subprocess.CompletedProcess(
                cmd, 0, f"{self.restarts.pop(0)}\n", "WARNING: Error parsing config file\n"
            )
        return subprocess.CompletedProcess(cmd, 0, "", "")


@pytest.fixture
def unhealthy(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_sleep(seconds: float) -> None:
        raise AssertionError("the wait must end before it sleeps")

    monkeypatch.setattr(stack, "is_healthy", lambda *args, **kwargs: False)
    monkeypatch.setattr(stack.time, "sleep", no_sleep)


def test_wait_fails_at_once_when_the_proxy_exited(home: Path, monkeypatch: pytest.MonkeyPatch, unhealthy: None) -> None:
    docker = Containers(
        {"litellm": "exited", "litellm_db": "running"}, {"litellm": "ImportError: boom\n", "litellm_db": ""}
    )
    monkeypatch.setattr(subprocess, "run", docker)

    with pytest.raises(stack.ProxyError) as error:
        stack.wait_healthy()

    assert "ImportError: boom" in str(error.value)
    assert "POSTGRES_PASSWORD" not in str(error.value)
    assert isinstance(error.value, TimeoutError)


@pytest.mark.parametrize(
    ("proxy_log", "db_log"),
    [
        ("", 'FATAL:  password authentication failed for user "litellm"'),
        ("Authentication failed against database server, the provided database credentials are not valid", ""),
    ],
)
def test_wait_explains_a_stale_database_volume(
    home: Path, monkeypatch: pytest.MonkeyPatch, unhealthy: None, proxy_log: str, db_log: str
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "mine")
    docker = Containers({"litellm": "exited", "litellm_db": "running"}, {"litellm": proxy_log, "litellm_db": db_log})
    monkeypatch.setattr(subprocess, "run", docker)

    with pytest.raises(stack.ProxyError) as error:
        stack.wait_healthy()

    message = str(error.value)
    assert "mine_postgres_data" in message
    assert "`ssebench proxy down --volumes`" in message
    assert "COMPOSE_PROJECT_NAME" in message
    assert all(cmd[-1] != "--follow" for cmd in docker.commands)


def test_wait_names_the_reset_of_the_caller(home: Path, monkeypatch: pytest.MonkeyPatch, unhealthy: None) -> None:
    docker = Containers({"litellm": "exited"}, {"litellm": "P1000: Authentication failed against database"})
    monkeypatch.setattr(subprocess, "run", docker)

    with pytest.raises(stack.ProxyError, match="ssebench demo down"):
        stack.wait_healthy(reset="ssebench demo down")


def test_wait_fails_when_docker_restarts_the_proxy_meanwhile(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    docker = Containers({"litellm": "running"}, {"litellm": "ImportError: boom\n"}, restarts=[2, 2, 3])
    monkeypatch.setattr(stack, "is_healthy", lambda *args, **kwargs: False)
    monkeypatch.setattr(stack.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(subprocess, "run", docker)

    with pytest.raises(stack.ProxyError, match="ImportError: boom"):
        stack.wait_healthy()

    assert docker.restarts == []


def test_wait_times_out_while_the_proxy_runs(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack, "is_healthy", lambda *args, **kwargs: False)
    monkeypatch.setattr(subprocess, "run", Containers({"litellm": "running"}, {}))

    with pytest.raises(stack.ProxyError, match="did not become healthy"):
        stack.wait_healthy(timeout=0)


def test_wait_returns_when_the_proxy_answers(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stack, "is_healthy", lambda *args, **kwargs: True)

    stack.wait_healthy()


def test_down_keeps_the_volume_unless_asked(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (home / ".env").write_text("LITELLM_MASTER_KEY=sk-test\nPOSTGRES_PASSWORD=pw\n")
    docker = Docker(None)
    monkeypatch.setattr(subprocess, "run", docker)

    stack.down()
    stack.down(volumes=True)

    plain, wiped = docker.compose()
    assert plain[-1:] == ["down"]
    assert wiped[-2:] == ["down", "--volumes"]


def proxy(id: str = "old", created: int = 0, started: int = 0, finished: int = 0, status: str = "running") -> str:
    """What `docker inspect` says of a proxy container; the times are minutes after noon."""
    created_at, started_at, finished_at = (
        f"2027-01-02T12:{at:02}:00.123456789Z" for at in (created, started, finished)
    )
    return f"{id} {created_at} {started_at} {finished_at} {status}"


@pytest.mark.parametrize(
    ("now", "broke"),
    [
        ([proxy()], False),
        ([proxy(started=10, finished=9)], True),
        ([proxy(finished=10, status="exited")], True),
        ([proxy(finished=10, status="restarting")], True),
        ([proxy("new", created=10, started=10)], True),
        # The run was graded at 12:20. A launch that waited for it replaces the proxy.
        ([proxy(started=21, finished=21)], False),
        ([proxy(finished=21, status="exited")], False),
        ([proxy("new", created=21, started=21)], False),
        ([proxy("new", created=21, status="created")], False),
        # Somebody took the stack down before a kept container ended.
        ([], False),
        (["old not-a-date not-a-date not-a-date exited"], False),
        (["something else"], False),
    ],
)
def test_the_proxy_broke_only_if_it_did_so_before_the_grade(
    now: list[str], broke: bool, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    containers = [proxy()]

    def docker(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if cmd[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(cmd, 0, "".join(f"{c.split()[0]} running\n" for c in containers), "")
        found = [c for c in containers if c.split()[0] == cmd[-1]]
        return subprocess.CompletedProcess(cmd, 0 if found else 1, "\n".join(found), "WARNING: a warning")

    monkeypatch.setattr(subprocess, "run", docker)
    before = stack.proxy_container()
    assert before is not None
    containers = now

    graded_at = datetime(2027, 1, 2, 12, 20, tzinfo=UTC).timestamp()
    assert stack.proxy_broke(before, graded_at) is broke


@pytest.mark.parametrize("answer", [FileNotFoundError("docker"), subprocess.TimeoutExpired("docker", 30), 1])
def test_docker_that_does_not_answer_does_not_say_that_the_proxy_broke(
    answer: Exception | int, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def docker(cmd: list[str], *, timeout: float, **_: object) -> subprocess.CompletedProcess[str]:
        if isinstance(answer, Exception):
            raise answer
        return subprocess.CompletedProcess(cmd, answer, "", "Cannot connect to the Docker daemon")

    monkeypatch.setattr(subprocess, "run", docker)
    assert stack.proxy_container() is None
    assert not stack.proxy_broke(stack.ProxyContainer(*proxy().split()), 1e12)


def test_down_leaves_the_proxy_to_the_runs_that_use_it_unless_forced(running: RunningStack) -> None:
    with pytest.raises(UserError, match=r"would fail: demo-1 \(run run-1\)\. .*--force"):
        stack.down(volumes=True)
    assert running.compose() == []

    stack.down(force=True)
    assert [cmd[-1] for cmd in running.compose()] == ["down"]
