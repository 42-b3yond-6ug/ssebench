"""The local LiteLLM proxy: the Docker Compose stack in `deploy/compose/`.

Every Compose call goes through `compose()`, so `ssebench run`, `ssebench proxy` and the just
recipes agree on the project name, the host port and the image registry. The network and URLs are
derived from the project name, which lets stacks with different names run side by side.

The proxy image bakes in its configuration from `models/` in the workspace. The image carries a hash
of those files as a label, and `up()` rebuilds the image when the hash no longer matches.
"""

import fcntl
import hashlib
import logging
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

import httpx

from ssebench import paths, settings
from ssebench.backends.base import JUDGE_LABEL, MODEL_LABEL, RESULTS_LABEL, RUN_ID_LABEL, TASK_LABEL
from ssebench.errors import UserError
from ssebench.pipe import REGISTRY, TAG

logger = logging.getLogger(__name__)

SERVICE = "litellm"
CONTAINER_PORT = 4000
CONFIG_LABEL = "ssebench.litellm-config"
RUNS_POLL_SECONDS = 5
REQUIRED_SECRETS = ("LITELLM_MASTER_KEY", "POSTGRES_PASSWORD")


def image() -> str:
    """The proxy image; the Compose file names the same one."""
    return f"{REGISTRY}/litellm:{TAG}"


EGRESS_POLICIES = ("restricted", "open")


def network() -> str:
    """The stack's default Compose network: a normal bridge with internet access, for the proxy."""
    return f"{settings.compose_project()}_default"


def agents_network() -> str:
    """The stack's internal network: it reaches the proxy but not the internet.

    Runs are on networks of their own (`ssebench.run_networks`); this one is for containers started by hand.
    """
    return f"{settings.compose_project()}_agents"


def service_url() -> str:
    """The proxy's URL from a container on the stack's network."""
    return f"http://{SERVICE}:{CONTAINER_PORT}"


def host_url() -> str:
    return f"http://localhost:{settings.litellm_port()}"


def health_url() -> str:
    return f"{host_url()}/health/liveliness"


def config_files() -> dict[str, Path]:
    """The files baked into the LiteLLM image, by their path in its build context: the model
    definitions and the image's own sources."""
    models = [p for p in paths.models_dir().glob("*") if p.suffix in (".yaml", ".yml")]
    image_sources = list((paths.home() / "images" / "litellm").glob("*"))
    return {
        **{f"models/{p.name}": p for p in sorted(models) if p.is_file()},
        **{f"images/litellm/{p.name}": p for p in sorted(image_sources) if p.is_file()},
    }


def config_hash() -> str:
    digest = hashlib.sha256()
    for name, path in sorted(config_files().items()):
        digest.update(name.encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()[:16]


@contextmanager
def build_context() -> Iterator[Path]:
    """A directory with the LiteLLM image's build context: `config_files()`, laid out for its Dockerfile.

    The models come from the workspace, which is not the directory of the Dockerfile in an installation
    without a checkout.
    """
    with tempfile.TemporaryDirectory(prefix="ssebench-litellm-") as tmp:
        context = Path(tmp)
        for name, path in config_files().items():
            (context / name).parent.mkdir(parents=True, exist_ok=True)
            _ = shutil.copy2(path, context / name)
        yield context


def compose_env() -> dict[str, str]:
    """Environment for Compose: `.env`, overridden by the process environment and resolved settings."""
    return {
        **settings.dotenv(),
        **os.environ,
        "SSEBENCH_REGISTRY": REGISTRY,
        "SSEBENCH_ENV_FILE": str(settings.env_file()),
        "SSEBENCH_VERSION": TAG,
        "LITELLM_PORT": str(settings.litellm_port()),
    }


def _compose_command(*args: str, overlays: Sequence[Path] = ()) -> list[str]:
    files = [paths.compose_file(), *overlays]
    return [
        "docker",
        "compose",
        "--project-name",
        settings.compose_project(),
        *(arg for file in files for arg in ("--file", str(file))),
        *args,
    ]


def compose(*args: str, overlays: Sequence[Path] = ()) -> None:
    """Run `docker compose` on the stack, with the Compose files in `overlays` layered over it."""
    _ = subprocess.run(_compose_command(*args, overlays=overlays), env=compose_env(), check=True)


def built_config() -> str | None:
    """The config hash the local LiteLLM image was built from, or None when there is no image."""
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", f'{{{{ index .Config.Labels "{CONFIG_LABEL}" }}}}', image()],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return None
    label = result.stdout.strip()
    return "" if label == "<no value>" else label


def check_secrets() -> None:
    for name in REQUIRED_SECRETS:
        _ = settings.require(name)


def build(current: str, force: bool = False) -> bool:
    """Build the LiteLLM image unless it was built from `current`; return whether it was built."""
    built = built_config()
    if built == current and not force:
        return False
    if built is None:
        logger.info(f"Building the LiteLLM image {image()}")
    elif built == current:
        logger.info(f"Rebuilding the LiteLLM image {image()}")
    else:
        logger.info(f"models/ changed since the LiteLLM image {image()} was built; rebuilding it")
    with build_context() as context:
        _ = subprocess.run(
            [
                "docker",
                "buildx",
                "build",
                "--load",
                "--file",
                str(context / "images" / "litellm" / "Dockerfile"),
                "--label",
                f"{CONFIG_LABEL}={current}",
                "--tag",
                image(),
                str(context),
            ],
            check=True,
        )
    return True


@contextmanager
def host_lock(name: str, waiting: str = "") -> Iterator[None]:
    """Hold the lock `name`, which one process of this user at a time can have. `waiting` is logged when another
    one has it."""
    path = Path(tempfile.gettempdir()) / f"ssebench-{os.getuid()}-{name}.lock"
    # Others can write to the directory too, so a link there is refused.
    lock = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting:
                logger.info(waiting)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
    finally:
        os.close(lock)


def _starting() -> AbstractContextManager[None]:
    """Hold the lock that lets one process at a time start the stack.

    Runs launched together each start it, and Compose fails on a container that another `up` is creating.
    """
    return host_lock(
        settings.compose_project(), "Waiting for another ssebench command, which is starting the LiteLLM proxy"
    )


def _would_restart(current: str) -> bool:
    """Whether `up()` would replace a container of the running stack: its image or its settings changed."""
    found = service_container(SERVICE)
    if found is None or found[1] != "running":
        return False
    if built_config() != current:
        return True
    # The image can be newer than the container, after `ssebench proxy build`.
    used = _docker_output("container", "inspect", "--format", "{{.Image}}", found[0])
    if used != _docker_output("image", "inspect", "--format", "{{.Id}}", image()):
        return True
    # Compose's own words on stderr say what is wrong with the settings.
    command = _compose_command("config", "--hash", "*")
    hashes = subprocess.run(command, env=compose_env(), stdout=subprocess.PIPE, text=True, check=True)
    for line in hashes.stdout.splitlines():
        service, _, wanted = line.partition(" ")
        container = service_container(service)
        label = '{{ index .Config.Labels "com.docker.compose.config-hash" }}'
        if container and _docker_output("container", "inspect", "--format", label, container[0]) != wanted:
            return True
    return False


def _graded(results: str) -> bool:
    try:
        return (Path(results) / "result.json").stat().st_size > 0
    except OSError:
        return False


def runs_in_progress() -> list[str]:
    """The runs whose agent or grader may be calling the proxy, as `<task> (run <ID>)`.

    A kept container that has its grade and a run without a model or a judge do not count.
    """
    from ssebench import run_networks  # imports this module
    from ssebench.models.model import NO_MODEL  # imports this module

    labels = (RUN_ID_LABEL, TASK_LABEL, MODEL_LABEL, JUDGE_LABEL, RESULTS_LABEL)
    on_proxy = (network(), agents_network(), *run_networks.names())
    networks = (option for name in on_proxy for option in ("--filter", f"network={name}"))
    out = subprocess.run(
        ["docker", "ps", *networks, "--filter", f"label={RUN_ID_LABEL}"]
        + ["--format", "\t".join(f'{{{{.Label "{label}"}}}}' for label in labels)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    runs = (line.split("\t") for line in out.splitlines())
    return sorted(
        f"{task} (run {run})"
        for run, task, model, judge, results in runs
        if (model != NO_MODEL or judge) and not _graded(results)
    )


def up(rebuild: bool = False, force: bool = False) -> None:
    """Start the stack, rebuilding the proxy first when its configuration changed.

    `compose up` replaces the proxy container when its image or its `.env` changed, and the calls of every
    agent at work then fail. So it waits for the runs in progress first, unless `force` is set.
    """
    check_secrets()
    waiting_for: list[str] = []
    while True:
        with _starting():
            current = config_hash()
            runs = runs_in_progress() if not force and (rebuild or _would_restart(current)) else []
            if not runs:
                built = build(current, force=rebuild)
                logger.info(f"Starting the LiteLLM proxy (project {settings.compose_project()}, {host_url()})")
                compose("up", "--detach")
                join_run_networks()
                break
        if runs != waiting_for:
            logger.warning(
                "The LiteLLM proxy has to restart to take its new configuration (models/, .env or version), which "
                f"would break the runs that use it. Waiting for {len(runs)} to end: {', '.join(runs)}. "
                "To restart it now, run `ssebench proxy up --force`. A kept container whose results are gone "
                "counts too; end it with `ssebench runs stop <run ID>`."
            )
            waiting_for = runs
        time.sleep(RUNS_POLL_SECONDS)
    if built:
        logger.info("The LiteLLM proxy now serves the current models/")


def join_run_networks() -> None:
    """Put the proxy on the network of every run: a replaced container is only on the stack's own."""
    from ssebench import run_networks  # imports this module

    run_networks.connect_proxy(run_networks.names())


def down(volumes: bool = False, force: bool = False) -> None:
    """Stop the stack. Its database volume is kept unless `volumes` is set.

    Raises:
        UserError: If runs in progress use the proxy, unless `force` is set.
    """
    if not force and (runs := runs_in_progress()):
        raise UserError(
            f"The LiteLLM proxy was not stopped, because these runs use it and would fail: {', '.join(runs)}. "
            "Wait for them to end, or stop it anyway with `ssebench proxy down --force`."
        )
    compose("down", *(["--volumes"] if volumes else []))


def is_healthy(timeout: float = 2.0) -> bool:
    try:
        return httpx.get(health_url(), timeout=timeout).status_code == 200
    except httpx.HTTPError:
        return False


DOCKER_ANSWER_SECONDS = 30


class ProxyContainer(NamedTuple):
    """The container of the proxy at one moment, with the times as Docker prints them."""

    id: str
    created: str
    started_at: str
    finished_at: str
    status: str


class ProxyError(TimeoutError):
    """The proxy did not become healthy: its container exited, or it did not answer in time.

    A `TimeoutError`, because callers already report that.
    """


# What the proxy or its database log when the volume holds another password than `.env`.
PASSWORD_MISMATCH = (
    "password authentication failed",
    "Authentication failed against database",
    "provided database credentials",
)
LOG_LINES = 25


def _docker_output(*args: str) -> str:
    """What `docker` answers, without the warnings that it prints beside it, or nothing when it fails."""
    result = subprocess.run(["docker", *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def _ps_service(service: str) -> list[str]:
    labels = (f"project={settings.compose_project()}", f"service={service}")
    return ["ps", "--all", *(a for label in labels for a in ("--filter", f"label=com.docker.compose.{label}"))]


def service_container(service: str) -> tuple[str, str] | None:
    """The ID and state (`running`, `exited`, ...) of a service's container in the stack, if it has one."""
    out = _docker_output(*_ps_service(service), "--format", "{{.ID}} {{.State}}")
    line = out.splitlines()[0].split() if out else []
    return (line[0], line[1]) if len(line) == 2 else None


def _docker_time(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def _ask_docker(*args: str) -> list[str]:
    """The words that `docker` answers; none when it fails, is missing or hangs."""
    try:
        result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=DOCKER_ANSWER_SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"Docker did not say how the LiteLLM proxy is: {e}")
        return []
    return result.stdout.split() if result.returncode == 0 else []


def _inspect_proxy(container: str) -> ProxyContainer | None:
    fields = "{{.Id}} {{.Created}} {{.State.StartedAt}} {{.State.FinishedAt}} {{.State.Status}}"
    answer = _ask_docker("container", "inspect", "--format", fields, container)
    return ProxyContainer(*answer) if len(answer) == 5 else None


def proxy_container() -> ProxyContainer | None:
    """The proxy's container as it is now, to ask `proxy_broke` later; None when the stack has none or Docker
    does not say."""
    found = _ask_docker(*_ps_service(SERVICE), "--format", "{{.ID}}")
    return _inspect_proxy(found[0]) if found else None


def proxy_broke(before: ProxyContainer, until: float) -> bool:
    """Whether the proxy crashed, restarted or was replaced after `before` was read and before `until`.

    A launch that waits for the runs in progress replaces the proxy as soon as they have their grades, while
    their containers still end, so the moment counts. Docker's restart count does not tell: it begins again
    when a stopped container is started, and a new container has its own.

    Without a proxy, or an answer from Docker, nothing shows that it broke: a kept container can be stopped
    days after its run, when somebody has long taken the stack down.
    """
    now = _inspect_proxy(before.id) or proxy_container()
    if now is None:
        return False
    try:
        if now.id != before.id:
            return _docker_time(now.created) < until
        if now.started_at != before.started_at:
            return _docker_time(now.started_at) < until
        return now.status != "running" and _docker_time(now.finished_at) < until
    except ValueError as e:
        logger.warning(f"Docker did not say when the LiteLLM proxy started: {e}")
        return False


def _log_tail(service: str) -> str:
    found = service_container(service)
    if found is None:
        return ""
    # Docker keeps the two streams of the container apart.
    logs = subprocess.run(["docker", "logs", "--tail", str(LOG_LINES), found[0]], capture_output=True, text=True)
    return "\n".join((logs.stdout + logs.stderr).strip().splitlines()[-LOG_LINES:]) if logs.returncode == 0 else ""


def exited_error(reset: str) -> ProxyError:
    """The error for a proxy container that exited: its last log lines, and the likely cause when known.

    `reset` is the command that removes the stack together with its database volume.
    """
    project = settings.compose_project()
    proxy_log = _log_tail(SERVICE)
    message = f"The LiteLLM proxy container exited before it became healthy (Compose project {project})."
    logs = proxy_log + _log_tail("litellm_db")
    if any(text in logs for text in PASSWORD_MISMATCH):
        message += (
            f"\n\nThe database volume {project}_postgres_data was created with another POSTGRES_PASSWORD than the "
            "one in .env, because Postgres keeps the password it was created with. Put the old password back in "
            f".env, or start with a new database by running `{reset}` (it deletes the proxy's stored keys and "
            "spend records), or give this workspace its own COMPOSE_PROJECT_NAME."
        )
    if proxy_log:
        message += f"\n\nThe end of the proxy's log:\n{proxy_log}"
    return ProxyError(message)


def wait_healthy(timeout: float = 180.0, interval: float = 2.0, reset: str = "ssebench proxy down --volumes") -> None:
    """Wait until the proxy answers; fail at once when its container exits, although Docker then restarts it."""
    url = health_url()
    logger.info(f"Waiting for the LiteLLM proxy at {url}...")
    deadline = time.monotonic() + timeout
    restarts: int | None = None
    while not is_healthy():
        found = service_container(SERVICE)
        if found is not None:
            count = int(_docker_output("inspect", "--format", "{{.RestartCount}}", found[0]) or 0)
            # A proxy that crashed during a run has restarted before, which is no failure of this start.
            restarts = count if restarts is None else restarts
            if found[1] in ("exited", "dead") or count > restarts:
                raise exited_error(reset)
        if time.monotonic() >= deadline:
            raise ProxyError(f"The LiteLLM proxy did not become healthy at {url} within {timeout:.0f}s")
        time.sleep(interval)
    logger.info("The LiteLLM proxy is healthy.")
