"""The Docker backend: a run is one or two containers on the local Docker daemon.

The task container runs in the foreground of a `docker run` process, so its output reaches this
process's terminal as it is written. The run directory is bind-mounted into it, which is why there is
nothing to collect afterwards. Layers are built with `docker buildx` and prebuilt images are pulled.
"""

import json
import logging
import signal
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import get_args, override

from ssebench import run_networks
from ssebench.arch import platform_args
from ssebench.backends.base import (
    PAIR_LABEL,
    RUN_ID_LABEL,
    STOP_GRACE_SECONDS,
    Backend,
    BackendError,
    ImageRequest,
    Images,
    ImageUnavailableError,
    Mount,
    RunHandle,
    RunInfo,
    RunSpec,
    RunState,
    SidecarPair,
    describe_command,
    write_agent_settings,
    write_judge_settings,
)
from ssebench.backends.images import prebuilt_images
from ssebench.middleware import SidecarToolLayerAgentRuntime, SidecarToolLayerEnvironment, ToolLayerContext
from ssebench.middleware.tools import AGENT_SETTINGS_LABEL
from ssebench.pipe import build_pipe

logger = logging.getLogger(__name__)

CONTAINER_ID_WAIT_SECONDS = 10
"""How long `stop` waits for `docker run` to create the container it is meant to stop."""
DAEMON_RETURN_SECONDS = 120
"""How long `wait` waits for a daemon that went away during a run, such as one that is being upgraded."""
DAEMON_POLL_SECONDS = 2

# No process gains another user's ids from a set-user-ID file, one that the agent or a check left included. The
# entrypoint needs none: it starts as root. The Kubernetes backend sets the same.
NO_PRIVILEGE_GAIN = ["--security-opt", "no-new-privileges"]


@dataclass(kw_only=True)
class DockerRun(RunHandle):
    """A run on the Docker daemon.

    `process` is the foreground `docker run` of the container the run waits for; a run found by
    `list_runs` has none and is identified by `container`.
    """

    process: subprocess.Popen[bytes] | None = None
    cidfile: Path | None = None
    """Where `docker run` writes the container's ID once it exists."""
    scratch: tempfile.TemporaryDirectory[str] | None = field(default=None, repr=False)
    container: str = ""
    pair: SidecarPair | None = None
    pair_id: str = ""
    """For a sidecar run found by `list_runs`, the label its two containers and its volumes share."""
    networks: Sequence[str] = ()
    removes_itself: bool = False
    """Whether Docker removes the container when it exits (`--rm`)."""
    started_at: float = 0.0


class DockerBackend(Backend):
    """Runs on the Docker daemon that the `docker` CLI is set up for.

    `network` names a Docker network for every run to join; by default each run gets one of its own, which
    follows its egress policy and has the LiteLLM proxy on it.
    """

    name = "docker"
    builds_images = True
    supports_exec = True
    supports_judge = True
    supports_agent_settings = True
    supports_command = True
    network: str | None = None

    def __init__(self, network: str | None = None) -> None:
        if network is not None:
            self.network = network

    # ==================== images ====================

    @override
    def prepare_images(self, request: ImageRequest) -> Images:
        if request.prebuilt:
            images = prebuilt_images(request)
            for image in {images.agent, images.environment} - {None}:
                assert image is not None
                self._pull(image, request.task.platform)
            return images
        return self._build(request)

    def _build(self, request: ImageRequest) -> Images:
        task, agent = request.task, request.agent
        metadata = task.get_task_metadata()
        context = ToolLayerContext(
            task_name=task.name,
            source_dir=metadata.source,
            language=metadata.language,
            plugins=request.plugins,
            platform=task.platform,
        )
        if request.mode == "sandbox":
            assert request.tool_layer is not None
            image = build_pipe([task, request.tool_layer(context), agent])
            logger.info(f"Build benchmark image {image}")
            return Images(agent=image)

        agent_image = build_pipe([SidecarToolLayerAgentRuntime(context), agent])
        logger.info(f"Built agent image {agent_image}")
        environment_image = build_pipe([task, SidecarToolLayerEnvironment(context)])
        logger.info(f"Built environment image {environment_image}")
        return Images(agent=agent_image, environment=environment_image)

    def _pull(self, image: str, platform: str | None) -> None:
        logger.info(f"Pulling {image}")
        pull = subprocess.run(["docker", "pull", *platform_args(platform), image], capture_output=True, text=True)
        if pull.returncode == 0:
            return
        present = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
        if present.returncode != 0:
            raise ImageUnavailableError(
                f"The prebuilt image {image} is not in the registry or on this machine: {pull.stderr.strip()}"
            )
        logger.warning(f"Could not pull {image}; using the copy on this machine: {pull.stderr.strip()}")

    @override
    def pin_image(self, image: str) -> str:
        # A run with another tool layer or from another checkout builds its image under the same name.
        inspect = subprocess.run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image], capture_output=True, text=True
        )
        return inspect.stdout.strip() if inspect.returncode == 0 else image

    @override
    def copy_from_image(self, image: str, path: PurePosixPath, dest: Path, platform: str | None = None) -> None:
        create = subprocess.run(
            ["docker", "create", *platform_args(platform), image, "true"], capture_output=True, text=True
        )
        if create.returncode != 0:
            raise RuntimeError(f"Could not create a container from {image}: {create.stderr.strip()}")
        container = create.stdout.strip()
        try:
            copy = subprocess.run(
                ["docker", "cp", "--follow-link", f"{container}:{path}", str(dest)], capture_output=True, text=True
            )
            if copy.returncode != 0:
                raise RuntimeError(f"Could not copy {path} from {image}: {copy.stderr.strip()}")
        finally:
            _ = subprocess.run(["docker", "rm", container], capture_output=True)

    # ==================== commands ====================

    def _network(self, spec: RunSpec) -> str:
        return self.network or run_networks.name(spec)

    @staticmethod
    def _mount_options(mounts: list[Mount]) -> list[str]:
        """`docker run` options for `mounts`. A read-only mount uses `--mount`, which refuses a source that is missing."""
        options: list[str] = []
        for mount in mounts:
            if mount.read_only:
                options += ["--mount", f"type={mount.kind},source={mount.source},target={mount.target},readonly"]
            else:
                options += ["-v", f"{mount.source}:{mount.target}"]
        return options

    @staticmethod
    def _env_options(env: Mapping[str, str]) -> list[str]:
        return [option for name, value in env.items() for option in ("-e", f"{name}={value}")]

    @staticmethod
    def _label_options(labels: Mapping[str, str]) -> list[str]:
        return [option for name, value in labels.items() for option in ("--label", f"{name}={value}")]

    def _pair_options(self, spec: RunSpec, pair: SidecarPair) -> list[str]:
        """The options both containers of a pair share."""
        return [
            *platform_args(spec.platform),
            *NO_PRIVILEGE_GAIN,
            "--network",
            self._network(spec),
            *self._label_options({PAIR_LABEL: pair.run_id}),
            *self._env_options(pair.shared_env()),
            *self._mount_options(pair.shared_mounts(spec.results, spec.archive)),
        ]

    def environment_options(self, spec: RunSpec) -> list[str]:
        """`docker run` options of the environment container of a sidecar run, before its image."""
        assert spec.sidecar is not None
        pair = spec.sidecar
        return [
            "--name",
            pair.environment_name,
            *self._pair_options(spec, pair),
            *self._env_options(pair.environment_env()),
            *self._label_options(spec.labels),
        ]

    def agent_options(self, spec: RunSpec) -> list[str]:
        """`docker run` options of the container the run waits for, before its image."""
        if spec.sidecar is not None:
            return [
                *self._pair_options(spec, spec.sidecar),
                *self._env_options(spec.env),
                *self._mount_options(list(spec.artifacts)),
            ]
        return [
            *platform_args(spec.platform),
            *NO_PRIVILEGE_GAIN,
            "--network",
            self._network(spec),
            *self._env_options(spec.env),
            *self._mount_options([spec.results, spec.archive, *spec.artifacts]),
            *self._label_options(spec.labels),
        ]

    def run_command(self, spec: RunSpec) -> list[str]:
        """The `docker run` command of the container the run waits for."""
        remove = [] if spec.keep else ["--rm"]
        return ["docker", "run", *remove, *self.agent_options(spec), spec.image, *spec.command]

    def environment_command(self, spec: RunSpec) -> list[str]:
        """The `docker run` command of the environment container of a sidecar run."""
        assert spec.sidecar is not None
        return ["docker", "run", "--detach", *self.environment_options(spec), spec.sidecar.environment_image]

    # ==================== the run ====================

    @override
    def image_takes_agent_settings(self, image: str) -> bool:
        result = subprocess.run(
            [
                "docker",
                "image",
                "inspect",
                "--format",
                f'{{{{ index .Config.Labels "{AGENT_SETTINGS_LABEL}" }}}}',
                image,
            ],
            capture_output=True,
            text=True,
        )
        return result.returncode == 0 and result.stdout.strip() == "1"

    @override
    def start(self, spec: RunSpec) -> RunHandle:
        if spec.agent_settings and not self.image_takes_agent_settings(spec.image):
            raise BackendError(f"The entrypoint of {spec.image} predates agent settings, so it would ignore them")
        # The run directory is bind-mounted, so the file is in place when the container starts.
        try:
            write_judge_settings(spec, Path(spec.results.source))
        except OSError as e:
            raise BackendError(f"Cannot write the judge's settings: {e}") from e
        try:
            write_agent_settings(spec, Path(spec.results.source))
        except OSError as e:
            raise BackendError(f"Cannot write the agent's settings: {e}") from e
        if self.network is None:
            run_networks.create(self._network(spec), spec.network.egress)
        pair = spec.sidecar
        if pair is not None:
            try:
                self.create_volumes(pair)
                # The empty source volume takes the project from the environment image, so that container
                # starts first; the agent container's entrypoint waits for the daemon.
                logger.info(f"Starting environment {pair.environment_name} (run {pair.run_id})")
                self._docker(
                    self.environment_command(spec), f"Starting the environment container {pair.environment_name}"
                )
            except BackendError:
                self.remove_pair(pair)
                self._remove_networks([self._network(spec)])
                raise

        scratch = tempfile.TemporaryDirectory(prefix="ssebench-run-")
        cidfile = Path(scratch.name) / "cid"
        command = self.run_command(spec)
        started_at = time.time()
        try:
            process = subprocess.Popen(
                [*command[:2], "--cidfile", str(cidfile), *command[2:]],
                # `docker run` passes SIGHUP on to the container even under `nohup`, so there it must not get one.
                start_new_session=signal.getsignal(signal.SIGHUP) == signal.SIG_IGN,
            )
        except BaseException:
            scratch.cleanup()
            if pair is not None:
                self.remove_pair(pair)
            self._remove_networks([self._network(spec)])
            raise
        return DockerRun(
            run_id=spec.run_id,
            name=pair.environment_name if pair else "",
            keep=spec.keep,
            process=process,
            cidfile=cidfile,
            scratch=scratch,
            pair=pair,
            networks=[self._network(spec)],
            removes_itself=not spec.keep,
            started_at=started_at,
        )

    @staticmethod
    def _docker(command: list[str], what: str) -> None:
        try:
            _ = subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        except subprocess.CalledProcessError as e:
            # The command line can hold the run's model key, so only its first words are reported.
            detail = (e.stderr or "").strip()
            raise BackendError(
                f"{what} failed: `{describe_command(command)}` exited with status {e.returncode}"
                + (f": {detail}" if detail else "")
            ) from e

    def _container_id(self, handle: DockerRun) -> str:
        """The ID of the container being waited on, once `docker run` has created it; empty if none."""
        if handle.container:
            return handle.container
        if handle.cidfile is None:
            return ""
        deadline = time.monotonic() + CONTAINER_ID_WAIT_SECONDS
        while True:
            try:
                container = handle.cidfile.read_text().strip()
            except OSError:
                container = ""
            if container or time.monotonic() >= deadline:
                handle.container = container
                return container
            time.sleep(0.1)

    @override
    def wait(self, handle: RunHandle, timeout: float | None = None) -> int:
        assert isinstance(handle, DockerRun)
        if handle.process is None:
            waited = subprocess.run(["docker", "wait", handle.container], capture_output=True, text=True)
            if waited.returncode != 0:
                raise BackendError(f"Could not wait for {handle.container}: {waited.stderr.strip()}")
            return int(waited.stdout.strip())
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            status = self._container_status(handle, handle.process.wait(timeout), deadline)
            if status != 0:
                events = self._events(handle)
                handle.out_of_memory = status == 128 + signal.SIGKILL and "oom" in events
                handle.stopped = "kill" in events
            return status
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"The run {handle.run_id} is still running after {timeout} seconds") from None
        except BaseException:
            handle.process.kill()
            raise

    @staticmethod
    def _events(handle: DockerRun) -> set[str]:
        """What happened to the run's container from outside: `oom` for a process that the kernel killed for want of
        memory, `kill` for a signal that somebody had Docker send.

        The container is gone by now, and Docker remembers its last 256 events only, so this is asked at once.
        """
        container = handle.cidfile.read_text().strip() if handle.cidfile and handle.cidfile.is_file() else ""
        if not container:
            return set()
        window = ["--since", f"{handle.started_at:.3f}", "--until", f"{time.time():.3f}"]
        filters = ["--filter", f"container={container}", "--filter", "event=oom", "--filter", "event=kill"]
        events = subprocess.run(
            ["docker", "events", *window, *filters, "--format", "{{.Action}}"], capture_output=True, text=True
        )
        return set(events.stdout.split())

    @staticmethod
    def _container_status(handle: DockerRun, status: int, deadline: float | None) -> int:
        """The exit status of the run's container, whose `docker run` ended with `status`.

        `docker run` also ends when it is killed or loses the daemon, and a container goes on without it: the
        daemon keeps containers running while it restarts when its `live-restore` is on. So after a failure the
        daemon is asked, and a container that still runs is waited for.

        Raises:
            subprocess.TimeoutExpired: If the container still runs at `deadline`.
        """
        if status == 0 or handle.cidfile is None:
            return status
        try:
            container = handle.cidfile.read_text().strip()
        except OSError:
            container = ""
        if not container:  # `docker run` failed before there was one
            return status

        def docker(*command: str) -> subprocess.CompletedProcess[str]:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            return subprocess.run(["docker", *command, container], capture_output=True, text=True, timeout=left)

        give_up = time.monotonic() + DAEMON_RETURN_SECONDS
        while True:
            state = docker("inspect", "--type", "container", "--format", "{{.State.Running}}")
            if state.returncode == 0 and state.stdout.strip() != "true":
                return status
            if state.returncode == 0:
                logger.warning(
                    f"`docker run` ended with status {status}, but its container still runs; waiting for it. "
                    f"Follow it with: docker logs --follow {container[:12]}"
                )
                waited = docker("wait")
                if waited.returncode == 0:
                    return int(waited.stdout.strip())
                give_up = time.monotonic() + DAEMON_RETURN_SECONDS
            elif "no such" in state.stderr.lower():
                return status
            elif time.monotonic() >= give_up:
                logger.error(
                    f"Docker does not say whether the container {container} still runs: {state.stderr.strip()}"
                )
                return status
            time.sleep(DAEMON_POLL_SECONDS)

    @override
    def logs(self, handle: RunHandle, *, follow: bool = False) -> Iterator[str]:
        assert isinstance(handle, DockerRun)
        container = self._container_id(handle)
        if not container:
            raise BackendError(f"The run {handle.run_id} has no container")
        command = ["docker", "logs", *(["--follow"] if follow else []), container]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert process.stdout is not None
        try:
            yield from process.stdout
        finally:
            if process.poll() is None:
                process.terminate()
            process.stdout.close()
            _ = process.wait()
        if process.returncode != 0:
            raise BackendError(
                f"Could not read the logs of {container}: `docker logs` exited with {process.returncode}"
            )

    @override
    def collect_results(self, handle: RunHandle, dest: Path) -> None:
        # The run directory is bind-mounted into the container, so the results are in place.
        logger.debug(f"The results of run {handle.run_id} are already in {dest}")

    @override
    def stop(self, handle: RunHandle, grace: int = STOP_GRACE_SECONDS) -> None:
        assert isinstance(handle, DockerRun)
        container = self._container_id(handle)
        # The agent container of a pair goes first: its entrypoint uses the daemon until it ends.
        containers = [c for c in self._pair_objects(handle, "ps", "--all", "--no-trunc") if c != container]
        if container:
            containers.append(container)
        for each in containers:
            _ = subprocess.run(["docker", "stop", "--time", str(grace), each], capture_output=True, text=True)

    @override
    def cleanup(self, handle: RunHandle) -> None:
        assert isinstance(handle, DockerRun)
        if handle.scratch is not None:
            handle.scratch.cleanup()
            handle.scratch = None
        if handle.keep:
            if handle.pair is not None:
                logger.info(f"Kept the containers and volumes labelled {PAIR_LABEL}={handle.pair.run_id}")
            return
        if handle.pair is not None:
            self.remove_pair(handle.pair)
        elif handle.pair_id:
            if containers := self._pair_objects(handle, "ps", "--all", "--no-trunc"):
                self._best_effort(["docker", "rm", "--force", *containers])
            if volumes := self._pair_objects(handle, "volume", "ls"):
                self._best_effort(["docker", "volume", "rm", *volumes])
        elif handle.process is None and handle.container:
            self._best_effort(["docker", "rm", "--force", handle.container])
        self._remove_networks(handle.networks)

    @staticmethod
    def _remove_networks(networks: Sequence[str]) -> None:
        try:
            run_networks.remove(networks)
        except BackendError as e:
            logger.warning(f"Failed to clean up: {e}")

    # ==================== reaching a run ====================

    @override
    def endpoint(self, handle: RunHandle, port: int) -> str:
        """The container's address on its Docker network, which a host with a Linux bridge can route to.

        Docker Desktop keeps that network inside a virtual machine; the address does not work there.
        """
        assert isinstance(handle, DockerRun)
        container = self._container_id(handle)
        if not container:
            raise BackendError(f"The run {handle.run_id} has no container")
        inspected = subprocess.run(
            ["docker", "inspect", "--type", "container", container], capture_output=True, text=True
        )
        if inspected.returncode != 0:
            raise BackendError(f"Could not inspect {container}: {inspected.stderr.strip()}")
        entry = json.loads(inspected.stdout)[0]
        if not entry.get("State", {}).get("Running"):
            raise BackendError(f"The run {handle.run_id} is not running")
        for network in (entry.get("NetworkSettings", {}).get("Networks") or {}).values():
            if network.get("IPAddress"):
                return f"http://{network['IPAddress']}:{port}"
            if network.get("GlobalIPv6Address"):
                return f"http://[{network['GlobalIPv6Address']}]:{port}"
        raise BackendError(f"The run {handle.run_id} has no address on a Docker network")

    @override
    def exec_argv(
        self,
        handle: RunHandle,
        command: Sequence[str],
        *,
        user: str | None = None,
        workdir: str | None = None,
        tty: bool = False,
        stdin: bool = False,
        env_names: Sequence[str] = (),
    ) -> list[str]:
        assert isinstance(handle, DockerRun)
        container = self._container_id(handle)
        if not container:
            raise BackendError(f"The run {handle.run_id} has no container")
        return [
            "docker",
            "exec",
            *(["--interactive"] if stdin or tty else []),
            *(["--tty"] if tty else []),
            *(["--user", user] if user else []),
            *(["--workdir", workdir] if workdir else []),
            # `-e NAME` takes the value from the docker client's own environment.
            *[option for name in env_names for option in ("--env", name)],
            container,
            *command,
        ]

    # ==================== sidecar pairs ====================

    def create_volumes(self, pair: SidecarPair) -> None:
        """Create the run-scoped volumes of `pair`."""
        for volume in pair.volumes:
            self._docker(
                ["docker", "volume", "create", "--label", f"{PAIR_LABEL}={pair.run_id}", volume],
                f"Creating the volume {volume}",
            )

    def remove_pair(self, pair: SidecarPair) -> None:
        """Remove the environment container and the volumes of `pair`; best effort."""
        self._best_effort(["docker", "rm", "--force", pair.environment_name])
        self._best_effort(["docker", "volume", "rm", *pair.volumes])

    @staticmethod
    def _pair_objects(handle: DockerRun, *listing: str) -> list[str]:
        """What `docker <listing>` finds of the pair of a found sidecar run; nothing for any other run."""
        if not handle.pair_id:
            return []
        command = ["docker", *listing, "--quiet", "--filter", f"label={PAIR_LABEL}={handle.pair_id}"]
        listed = subprocess.run(command, capture_output=True, text=True)
        if listed.returncode != 0:
            raise BackendError(f"Could not list what belongs to the run {handle.run_id}: {listed.stderr.strip()}")
        return listed.stdout.split()

    @staticmethod
    def _best_effort(command: list[str]) -> None:
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            logger.warning(f"Failed to clean up: {result.stderr.strip()}")

    # ==================== finding runs ====================

    @override
    def list_runs(self, labels: Mapping[str, str] | None = None) -> list[RunInfo]:
        filters = [option for name, value in (labels or {}).items() for option in ("--filter", f"label={name}={value}")]
        listed = subprocess.run(
            ["docker", "ps", "--all", "--quiet", "--no-trunc", *filters], capture_output=True, text=True
        )
        if listed.returncode != 0:
            raise BackendError(f"Could not list the runs: {listed.stderr.strip()}")
        containers = listed.stdout.split()
        if not containers:
            return []
        inspected = subprocess.run(["docker", "inspect", *containers], capture_output=True, text=True)
        if inspected.returncode != 0:
            raise BackendError(f"Could not inspect the runs: {inspected.stderr.strip()}")
        return [self._info(entry) for entry in json.loads(inspected.stdout)]

    @staticmethod
    def _info(entry: dict[str, object]) -> RunInfo:
        config = entry.get("Config")
        state = entry.get("State")
        config = config if isinstance(config, dict) else {}
        state = state if isinstance(state, dict) else {}
        labels = {str(k): str(v) for k, v in (config.get("Labels") or {}).items()}
        status = str(state.get("Status", ""))
        run_state: RunState = "unknown"
        for known in get_args(RunState):
            if status == known:
                run_state = known
        container = str(entry.get("Id", ""))
        run_id = labels.get(RUN_ID_LABEL, "")
        attached = entry.get("NetworkSettings")
        networks = attached.get("Networks") if isinstance(attached, dict) else None
        return RunInfo(
            run_id=run_id,
            name=str(entry.get("Name", "")).lstrip("/"),
            state=run_state,
            exit_code=int(str(state["ExitCode"])) if run_state == "exited" and "ExitCode" in state else None,
            image=str(config.get("Image", "")),
            labels=labels,
            created_at=str(entry["Created"]) if entry.get("Created") else None,
            handle=DockerRun(
                run_id=run_id,
                name=str(entry.get("Name", "")).lstrip("/"),
                container=container,
                pair_id=labels.get(PAIR_LABEL, ""),
                networks=list(networks or ()),
            ),
        )
