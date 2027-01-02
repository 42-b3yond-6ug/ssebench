"""The Kubernetes backend: a run is one Job.

The Job's pod has the task container, which runs a prebuilt image as it is, and a collector that only
waits (see `manifests`). The run's environment and files are a Secret, its network policy a NetworkPolicy,
both owned by the Job. Results are two `emptyDir` volumes; once the task container has exited, the backend
reads them out of the collector through the API, as `kubectl cp` does, and lets the collector exit. Nothing
needs a storage class or a shared file system, and the runner may be outside the cluster.
"""

import base64
import binascii
import contextlib
import io
import logging
import shlex
import signal
import sys
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Buffer, Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib.util import find_spec
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar, override

from ssebench.backends.base import (
    RUN_ID_LABEL,
    STOP_GRACE_SECONDS,
    Backend,
    BackendError,
    ImageRequest,
    Images,
    ImageUnavailableError,
    ProxyEndpoint,
    RunHandle,
    RunInfo,
    RunSpec,
    RunState,
)
from ssebench.backends.images import prebuilt_images
from ssebench.backends.kubernetes import archive, config, forward, manifests
from ssebench.backends.kubernetes.api import INSTALL_HINT, Kind, KubeApi, KubeClient, KubeError
from ssebench.backends.kubernetes.config import KubernetesConfig
from ssebench.errors import UserError

logger = logging.getLogger(__name__)

POLL_SECONDS = 1.0
"""How often `wait` reads the pod's state."""
MAX_API_FAILURES = 10
"""How many calls in a row may fail before `wait` gives up on the cluster."""
REFUSED = frozenset({401, 403, 404})
"""The answers of a cluster that is there and says no; asking again does not change them."""
IMAGE_PULL_PATIENCE = 90.0
"""How long a container may stay in an image pull error before the run fails; the kubelet keeps retrying."""
WAITING_LOG_AFTER = 30.0
"""How long a run may take to start before `wait` says what it waits for."""
WAITING_LOG_SECONDS = 900.0
"""How often `wait` says it again."""
LOG_JOIN_SECONDS = 15.0
"""How long `wait` gives the log forwarder to write the container's last lines."""

START_ANNOTATION = "ssebench.start-id"
"""On a run's first object: which `start` made it."""

RUN_KINDS: tuple[Kind, ...] = ("job", "secret", "networkpolicy")
"""The objects of a run, which share its name, in the order to delete them: the Job takes the pod with it."""

# Reasons for which a container that is waiting will not start without someone changing the pod.
FATAL_WAITING = frozenset({"InvalidImageName", "CreateContainerConfigError", "ErrImageNeverPull"})
IMAGE_PULL_ERRORS = frozenset({"ErrImagePull", "ImagePullBackOff"})

SIDECAR_UNSUPPORTED = (
    "Sidecar mode is not supported by the Kubernetes backend: its two containers would need the project's "
    "files copied into a shared volume before they start. Use sandbox mode."
)


@dataclass(kw_only=True)
class KubernetesRun(RunHandle):
    """A run on the cluster: `name` is the Job, and the Secret and NetworkPolicy of the run share it."""

    pod: str = ""
    stop_again: int | None = None
    """The grace period of a `stop` that did not reach the cluster; `wait` makes it again."""
    unread: bool = False
    """Whether results that this host does not have may still be in the pod."""
    begun: bool = False
    """Whether `wait` saw that the task container had started."""
    abandoned: bool = False
    """Whether `wait` gave up before that. Nobody would read the run if it started later, so its Job goes, kept or not."""
    forwarder: threading.Thread | None = field(default=None, repr=False)
    finished: threading.Event = field(default_factory=threading.Event, repr=False)
    """Set when the run no longer needs its log forwarded."""
    pulling_since: float | None = None
    placed_since: float | None = None
    """When `wait` first saw the pod on a node."""
    log_waiting_at: float | None = None
    """When `wait` says next what the run waits for."""


def _status(pod: Mapping[str, Any], container: str) -> Mapping[str, Any]:
    """The status of a container of `pod`; empty until the kubelet reports one."""
    for status in pod.get("status", {}).get("containerStatuses") or []:
        if status.get("name") == container:
            return status
    return {}


def _state(status: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    """`waiting`, `running` or `terminated`, with the details of that state."""
    for name in ("terminated", "running", "waiting"):
        detail = (status.get("state") or {}).get(name)
        if detail is not None:
            return name, detail
    return "waiting", {}


def _describe_pod(pod: Mapping[str, Any]) -> str:
    """Why a pod is not running, in the words of its conditions and of the task container."""
    status = pod.get("status", {})
    reasons: list[str] = []
    for condition in status.get("conditions") or []:
        if condition.get("status") == "False" and condition.get("message"):
            reasons.append(f"{condition.get('reason', condition.get('type'))}: {condition['message']}")
    _, detail = _state(_status(pod, manifests.TASK_CONTAINER))
    if detail.get("reason"):
        reasons.append(f"{detail['reason']}: {detail.get('message', '')}".rstrip(": "))
    if status.get("reason"):
        reasons.append(f"{status['reason']}: {status.get('message', '')}".rstrip(": "))
    return "; ".join(reasons) or "no reason reported"


def _duration(seconds: int) -> str:
    for size, unit in ((3600, "hours"), (60, "minutes")):
        if seconds >= 2 * size and seconds % size == 0:
            return f"{seconds // size} {unit}"
    return f"{seconds} seconds"


class _Written:
    """The lines of a container's log that were written, to go on after them when a new stream repeats some.

    A timestamp does not tell whether a line was written: CRI-O gives all the lines it reads at once the same one,
    and a line of stderr can carry an earlier one than the line of stdout before it.
    """

    OVERLAP: ClassVar[timedelta] = timedelta(seconds=60)
    """How much of the output is kept to recognize in a resumed stream, which starts about two seconds back."""

    MAX_LINES: ClassVar[int] = 1_000_000
    """How many lines are kept at most, which the agent can fill within the overlap."""

    def __init__(self) -> None:
        self.newest: datetime | None = None
        self._ahead = 0.0
        """How many seconds the node's clock is ahead of this host's, as far as the lines have shown."""
        self._recent: deque[tuple[datetime, int]] = deque()
        """The time and the hash of each line: the agent can fill the log faster than memory would hold it."""
        self._dropped_before: datetime | None = None

    def since_seconds(self) -> int | None:
        """How far back a new stream has to start so that no line is missing; None before the first line.

        The kubelet counts back from the node's time, which also stamps the lines.
        """
        if self.newest is None:
            return None
        since_stamp = (datetime.now(UTC) - self.newest).total_seconds()
        return int(max(since_stamp + self._ahead, 0)) + 2

    def rest(self, lines: Iterable[str]) -> Iterator[str | None]:
        """The lines of a new stream without their timestamps, and None for each that was written before."""
        repeated = Counter(known for _, known in self._recent)
        horizon = self._dropped_before
        for raw in lines:
            stamp, _, line = raw.partition(" ")
            moment = _timestamp(stamp)
            # When this clock is ahead of the node's, the stream starts before what is kept.
            known = hash(raw)
            if repeated[known] > 0 or (horizon is not None and moment is not None and moment < horizon):
                repeated[known] -= 1
                yield None
                continue
            if moment is not None:
                self.newest = max(self.newest or moment, moment)
                # A line can arrive late, but not before it was written, so the largest difference is the closest.
                self._ahead = max(self._ahead, (moment - datetime.now(UTC)).total_seconds())
                self._recent.append((moment, known))
                while self._recent[0][0] < self.newest - self.OVERLAP:
                    self._dropped_before = self.newest - self.OVERLAP
                    _ = self._recent.popleft()
                if len(self._recent) > self.MAX_LINES:
                    dropped = self._recent.popleft()[0] + timedelta.resolution
                    self._dropped_before = max(self._dropped_before or dropped, dropped)
            yield line


def _timestamp(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _decode(chunks: Iterator[str]) -> Iterator[bytes]:
    """The bytes that the base64 text in `chunks` stands for, without holding them all."""
    pending = ""
    for chunk in chunks:
        pending += "".join(chunk.split())
        usable = len(pending) - len(pending) % 4
        yield base64.b64decode(pending[:usable], validate=True)
        pending = pending[usable:]
    if pending:
        yield base64.b64decode(pending, validate=True)


class _Decoded(io.RawIOBase):
    """`_decode` as a file, which takes no more of `chunks` than is read from it."""

    def __init__(self, chunks: Iterator[str]) -> None:
        super().__init__()
        self._parts: Iterator[bytes] = _decode(chunks)
        self._rest: memoryview = memoryview(b"")

    @override
    def readable(self) -> bool:
        return True

    @override
    def readinto(self, buffer: Buffer, /) -> int:
        target = memoryview(buffer)
        while not self._rest:
            part = next(self._parts, None)
            if part is None:
                return 0
            self._rest = memoryview(part)
        count = min(len(target), len(self._rest))
        target[:count] = self._rest[:count]
        self._rest = self._rest[count:]
        return count


class KubernetesBackend(Backend):
    """Runs on the cluster that the kubeconfig, or the pod's service account, points to.

    It runs prebuilt images only. `config` holds the settings; by default they are the `SSEBENCH_K8S_*`
    settings. `api` is the cluster; by default the official client, created on first use.
    """

    name = "kubernetes"
    builds_images = False
    supports_exec = True
    supports_command = True
    artifact_limit = manifests.MAX_ARTIFACT_BYTES

    def __init__(self, config: KubernetesConfig | None = None, api: KubeApi | None = None) -> None:
        if api is None and find_spec("kubernetes") is None:
            raise BackendError(INSTALL_HINT)
        self.config = config or KubernetesConfig.from_settings()
        self._api = api
        self._lock = threading.Lock()

    @property
    def api(self) -> KubeApi:
        with self._lock:
            if self._api is None:
                try:
                    self._api = KubeClient(self.config.namespace, self.config.context)
                except KubeError as e:
                    raise BackendError(str(e)) from e
            return self._api

    @override
    def proxy(self) -> ProxyEndpoint:
        namespace = self.api.namespace
        return ProxyEndpoint(
            host_url=config.host_url(self.config, namespace), service_url=config.service_url(self.config, namespace)
        )

    # ==================== images ====================

    @override
    def prepare_images(self, request: ImageRequest) -> Images:
        if request.mode == "sidecar":
            raise UserError(SIDECAR_UNSUPPORTED)
        if not request.prebuilt:
            raise UserError("The kubernetes backend runs prebuilt images; use --prebuilt")
        # The nodes pull the images, so all that can be checked here is the access to the cluster.
        try:
            _ = self.api.find("job", f"{manifests.MANAGED_BY[0]}={manifests.MANAGED_BY[1]}")
        except KubeError as e:
            raise ImageUnavailableError(f"Cannot use the cluster (namespace {self.api.namespace}): {e}") from e
        return prebuilt_images(request)

    @override
    def copy_from_image(self, image: str, path: PurePosixPath, dest: Path, platform: str | None = None) -> None:
        name = f"ssebench-copy-{uuid.uuid4().hex[:10]}"
        body = manifests.copy_pod(image, str(path), name, self.config)
        try:
            _ = self.api.create("pod", body)
        except (KubeError, BackendError) as e:
            raise RuntimeError(f"Could not start a pod to copy {path} from {image}: {e}") from e
        try:
            finished = self._wait_copy(name)
            if finished != "Succeeded":
                raise RuntimeError(f"Could not copy {path} from {image}: the pod {finished.lower()}")
            with dest.open("wb") as out:
                out.writelines(_decode(self.api.pod_log(name, "copy")))
        except (KubeError, binascii.Error, OSError) as e:
            raise RuntimeError(f"Could not copy {path} from {image}: {e}") from e
        finally:
            try:
                self.api.delete("pod", name, grace_seconds=0)
            except KubeError as e:
                logger.warning(f"Could not remove the pod {name}: {e}")

    def _wait_copy(self, name: str) -> str:
        """The phase in which the copy pod ended: `Succeeded`, or `Failed` with the reason logged."""
        started = time.monotonic()
        while True:
            pod = self._retry(lambda: self.api.read("pod", name))
            if pod is None:
                raise RuntimeError(f"The pod {name} disappeared")
            phase = pod.get("status", {}).get("phase", "")
            if phase in ("Succeeded", "Failed"):
                if phase == "Failed":
                    logger.error(f"The copy pod failed: {_describe_pod(pod)}")
                return phase
            waiting = _state(_status(pod, "copy"))
            if waiting[0] == "waiting" and waiting[1].get("reason") in FATAL_WAITING | IMAGE_PULL_ERRORS:
                if time.monotonic() - started > IMAGE_PULL_PATIENCE:
                    raise RuntimeError(f"The image cannot be started: {_describe_pod(pod)}")
            if time.monotonic() - started > self.config.start_timeout + manifests.PULL_SECONDS + manifests.COPY_SECONDS:
                raise RuntimeError(f"The copy pod did not finish in time: {_describe_pod(pod)}")
            time.sleep(POLL_SECONDS)

    # ==================== the run ====================

    @override
    def start(self, spec: RunSpec) -> RunHandle:
        if spec.sidecar is not None:
            raise BackendError(SIDECAR_UNSUPPORTED)
        if spec.judge_settings is not None:
            # The pod's results volume starts empty, so the judge's settings have no way in that avoids its env.
            raise BackendError("The Kubernetes backend does not support detect runs yet")
        if spec.agent_settings:
            # The pod's results volume starts empty, so the settings file has no way in yet.
            raise BackendError("The Kubernetes backend does not support agent settings (--agent-setting) yet")
        api = self.api
        name = manifests.object_name(spec.run_id)
        try:
            artifacts = manifests.read_artifacts(spec.artifacts)
        except OSError as e:
            raise BackendError(f"Cannot read a file for the run: {e}") from e

        proxy_url = config.service_url(self.config, api.namespace)
        handle = KubernetesRun(run_id=spec.run_id, name=name, keep=spec.keep)
        created: list[Kind] = []
        unsure: list[Kind] = []
        policy = manifests.network_policy(spec, self.config, name, api.namespace, proxy_url)
        start_id = uuid.uuid4().hex
        policy["metadata"].setdefault("annotations", {})[START_ANNOTATION] = start_id

        def create(kind: Kind, body: Mapping[str, Any]) -> dict[str, Any]:
            try:
                made = api.create(kind, body)
            except BaseException as e:
                # The answer can be lost after the object was made, to a Ctrl+C too. A name that already
                # holds an object of this run is this run's own, so that object is removed too.
                answer = e.status if isinstance(e, KubeError) else None
                if created and answer != 409:
                    created.append(kind)
                elif answer != 409 and answer not in REFUSED:
                    unsure.append(kind)
                    made_here = self._made(kind, name, start_id)
                    if made_here is not None:
                        unsure.clear()
                    if made_here:
                        created.append(kind)
                raise
            created.append(kind)
            return made

        try:
            _ = create("networkpolicy", policy)
            _ = create("secret", manifests.secret(spec, name, artifacts))
            job = create("job", manifests.job(spec, self.config, name, artifacts))
            owned: tuple[Kind, ...] = ("secret", "networkpolicy")
            owner = [
                {
                    "apiVersion": "batch/v1",
                    "kind": "Job",
                    "name": name,
                    "uid": job["metadata"]["uid"],
                    "blockOwnerDeletion": False,
                }
            ]
            for kind in owned:
                api.patch(kind, name, {"metadata": {"ownerReferences": owner}})
        except BaseException as e:
            try:
                self._remove(handle, created)
            finally:
                for kind in unsure:
                    logger.error(
                        f"The {kind} {name} may still be in the cluster, or belong to another run of that name. "
                        "If it is not another run's, delete it with "
                        f"`kubectl {self._context_option()}delete -n {api.namespace} {kind}/{name}`"
                    )
            if not isinstance(e, KubeError):
                raise
            reason = f"the name {name} is taken by another run" if e.status == 409 else str(e)
            raise BackendError(f"Could not start the run {spec.run_id}: {reason}") from e
        logger.info(f"Started the job {name} in namespace {api.namespace}")

        handle.forwarder = threading.Thread(target=self._forward_logs, args=(handle,), name=f"logs-{name}", daemon=True)
        handle.forwarder.start()
        return handle

    def _made(self, kind: Kind, name: str, start_id: str) -> bool | None:
        """Whether the object is there and the `start` with this ID made it, and not another run of the same name.

        None if the cluster does not say.
        """
        try:
            # The Role grants `patch` on these objects but not `get`; an empty patch changes nothing and returns one.
            metadata = self._retry(lambda: self.api.patch(kind, name, {}))["metadata"]
        except KubeError as e:
            if e.status == 404:
                return False
            logger.warning(f"Could not check whether the {kind} {name} was created: {e}")
            return None
        return (metadata.get("annotations") or {}).get(START_ANNOTATION) == start_id

    def _remove(self, handle: KubernetesRun, kinds: Collection[Kind] = RUN_KINDS) -> None:
        """Delete the objects of a run, or only those of `kinds`; what cannot be deleted is logged."""
        wanted: list[Kind] = [kind for kind in RUN_KINDS if kind in kinds]
        left = list(wanted)
        failed = False
        try:
            for kind in wanted:

                def delete(kind: Kind = kind) -> None:
                    self.api.delete(kind, handle.name)

                try:
                    # After one object could not be deleted, the cluster had its time to come back.
                    delete() if failed else self._retry(delete)
                    left.remove(kind)
                except KubeError as e:
                    logger.warning(f"Could not delete the {kind} {handle.name}: {e}")
                    failed = True
        finally:  # a Ctrl+C during the retries must not hide what is left
            if left:
                objects = " ".join(f"{kind}/{handle.name}" for kind in left)
                going = ", and the run may still be going" if "job" in left else ""
                logger.error(
                    f"Parts of the run {handle.run_id} are still in the cluster{going}. Delete them with "
                    f"`kubectl {self._context_option()}delete -n {self.api.namespace} {objects}`"
                )

    def _context_option(self) -> str:
        """The option that makes a `kubectl` command in a message use this backend's cluster."""
        return f"--context {shlex.quote(self.config.context)} " if self.config.context else ""

    def _pod(self, handle: KubernetesRun) -> dict[str, Any] | None:
        """The run's newest pod, or None while the Job has none."""
        pods = self.api.find("pod", f"job-name={handle.name}")
        if not pods:
            return None
        pod = max(pods, key=lambda p: p["metadata"].get("creationTimestamp", ""))
        handle.pod = pod["metadata"]["name"]
        return pod

    def _forward_logs(self, handle: KubernetesRun) -> None:
        """Copy the task container's output to this process's stdout as it is written, until it exits.

        A stream that ends before the container does is resumed after the last line written, also when it ends
        because the cluster does not answer for a while.
        """
        written = _Written()
        failures = 0
        while True:
            # The container can exit while the stream is down; then what it wrote last is still to come.
            ending = handle.finished.is_set()
            try:
                pod = self._pod(handle)
                if pod is not None and self._started(pod):
                    stream = self.api.pod_log(
                        handle.pod,
                        manifests.TASK_CONTAINER,
                        follow=not ending,
                        timestamps=True,
                        since_seconds=written.since_seconds(),
                    )
                    for line in written.rest(stream):
                        failures = 0
                        if line is not None:
                            _ = sys.stdout.write(line + "\n")
                            sys.stdout.flush()
                    pod = self._pod(handle)
                    if pod is not None and _state(_status(pod, manifests.TASK_CONTAINER))[0] == "terminated":
                        return
                failures = 0
            except KubeError as e:
                # Until the run starts, `wait` decides how long an outage may last.
                failures = failures + 1 if handle.begun else 0
                if failures >= MAX_API_FAILURES:
                    logger.warning(f"Stopped forwarding the output of {handle.name}: {e}")
                    return
            if ending:
                return
            _ = handle.finished.wait(POLL_SECONDS)

    @staticmethod
    def _started(pod: Mapping[str, Any]) -> bool:
        return _state(_status(pod, manifests.TASK_CONTAINER))[0] != "waiting"

    @override
    def wait(self, handle: RunHandle, timeout: float | None = None) -> int:
        assert isinstance(handle, KubernetesRun)
        try:
            return self._wait(handle, timeout)
        except BackendError:
            handle.abandoned = not handle.begun
            raise

    def _wait(self, handle: KubernetesRun, timeout: float | None) -> int:
        give_up = None if timeout is None else time.monotonic() + timeout
        start_by = time.monotonic() + self.config.start_timeout
        failures = 0
        while True:
            try:
                status = self._poll(handle, start_by)
                failures = 0
            except KubeError as e:
                failures += 1
                # A run that has not started loses nothing in an outage, and could still start after it.
                patient = not (handle.begun or handle.stopped or e.status in REFUSED) and time.monotonic() <= start_by
                if failures >= MAX_API_FAILURES and not patient:
                    handle.unread = handle.begun and not handle.stopped
                    raise BackendError(
                        f"Lost the cluster while waiting for {handle.name}: {e}", public="the cluster did not answer"
                    ) from e
                if failures == MAX_API_FAILURES:
                    logger.warning(
                        "The cluster does not answer. The run had not started, so it stays in the cluster and is asked "
                        f"for again, {_duration(self.config.start_timeout)} at most since it was launched: {e}"
                    )
                status = None
            if status is not None:
                self._join_forwarder(handle)
                return status
            if failures == 0 and handle.stop_again is not None:
                self.stop(handle, handle.stop_again)
            if give_up is not None and time.monotonic() >= give_up:
                raise TimeoutError(f"The run {handle.run_id} is still running after {timeout} seconds")
            time.sleep(POLL_SECONDS)

    def _poll(self, handle: KubernetesRun, start_by: float) -> int | None:
        """The exit status of the task container if it has exited, None while it has not."""
        pod = self._pod(handle)
        if pod is None:
            job = self.api.read("job", handle.name)
            if job is None:
                if handle.stopped:
                    return 128 + signal.SIGTERM
                raise BackendError(f"The job {handle.name} is gone", public="the run's job was deleted")
            failed = self._failed_condition(job)
            if failed is not None:
                raise BackendError(
                    f"The job {handle.name} failed, and its pod is gone: {failed}", public="the cluster ended the run"
                )
            self._check_start(handle, start_by, "the cluster has not made its pod, for example because of a quota")
            return None

        state, detail = _state(_status(pod, manifests.TASK_CONTAINER))
        phase = pod.get("status", {}).get("phase", "")
        handle.begun = handle.begun or state != "waiting"
        if state == "terminated":
            handle.out_of_memory = detail.get("reason") == "OOMKilled"
            return int(detail.get("exitCode", 1))
        if phase in ("Succeeded", "Failed"):
            if handle.stopped:
                return 128 + signal.SIGKILL
            raise BackendError(
                f"The pod {handle.pod} ended without a result: {_describe_pod(pod)}", public="the cluster ended the run"
            )
        if state == "waiting":
            reason = detail.get("reason", "")
            if reason in FATAL_WAITING:
                raise BackendError(
                    f"The run's container cannot start: {reason}: {detail.get('message', '')}",
                    public=f"the run's container could not start: {reason}",
                )
            if reason in IMAGE_PULL_ERRORS:
                handle.pulling_since = handle.pulling_since or time.monotonic()
                if time.monotonic() - handle.pulling_since > IMAGE_PULL_PATIENCE:
                    raise BackendError(
                        f"Cannot pull the image of the run: {reason}: {detail.get('message', '')}",
                        public=f"the image of the run could not be pulled: {reason}",
                    )
            if pod.get("spec", {}).get("nodeName"):
                handle.placed_since = handle.placed_since or time.monotonic()
            self._check_start(handle, start_by, _describe_pod(pod))
        return None

    def _check_start(self, handle: KubernetesRun, start_by: float, why: str) -> None:
        """Fail a run that has waited too long to start, and say now and then what it waits for."""
        now = time.monotonic()
        if handle.placed_since is None:
            limit, where = self.config.start_timeout, "a node"
        else:
            start_by = handle.placed_since + manifests.PULL_SECONDS
            limit, where = manifests.PULL_SECONDS, "its container to start"
        if now > start_by:
            waited = f"run waited {_duration(limit)} for {where} and never started"
            raise BackendError(f"The {waited}: {why}", public=f"the {waited}")
        handle.log_waiting_at = handle.log_waiting_at or now + WAITING_LOG_AFTER
        if now >= handle.log_waiting_at:
            handle.log_waiting_at = now + WAITING_LOG_SECONDS
            logger.info(f"The run waits for {where}, {_duration(limit)} at most: {why}")

    @staticmethod
    def _failed_condition(job: Mapping[str, Any]) -> str | None:
        for condition in job.get("status", {}).get("conditions") or []:
            if condition.get("type") == "Failed" and condition.get("status") == "True":
                return f"{condition.get('reason', 'Failed')}: {condition.get('message', '')}".rstrip(": ")
        return None

    def _join_forwarder(self, handle: KubernetesRun) -> None:
        handle.finished.set()
        if handle.forwarder is not None and handle.forwarder is not threading.current_thread():
            handle.forwarder.join(LOG_JOIN_SECONDS)

    @override
    def logs(self, handle: RunHandle, *, follow: bool = False) -> Iterator[str]:
        assert isinstance(handle, KubernetesRun)
        try:
            pod = self._pod(handle)
            if pod is None:
                raise BackendError(f"The run {handle.run_id} has no pod")
            yield from self.api.pod_log(handle.pod, manifests.TASK_CONTAINER, follow=follow, patient=True)
        except KubeError as e:
            raise BackendError(f"Could not read the logs of {handle.name}: {e}") from e

    # ==================== results ====================

    @override
    def collect_results(self, handle: RunHandle, dest: Path) -> None:
        assert isinstance(handle, KubernetesRun)
        what = "results"
        # Whatever ends this early, a full disk here too, leaves the only copy in the pod.
        handle.unread = True
        try:
            pod = self._retry(lambda: self._pod(handle))
            if pod is None or _state(_status(pod, manifests.COLLECTOR_CONTAINER))[0] != "running":
                handle.unread = False
                if handle.stopped:
                    logger.warning(f"The run {handle.run_id} was stopped before its results could be read")
                    return
                why = _describe_pod(pod) if pod else "the pod is gone"
                raise BackendError(f"The results of {handle.name} are no longer in the cluster: {why}")
            self._retry(lambda: self._fetch(handle, manifests.COLLECTOR_RESULTS, dest))
            what = "agent's archive"
            self._retry(lambda: self._fetch(handle, manifests.COLLECTOR_ARCHIVE, dest / "archive"))
        except KubeError as e:
            if e.status == 404:
                # A node can answer so for a pod that is still there; only the pod's absence means nothing is left.
                with contextlib.suppress(KubeError):
                    handle.unread = self._pod(handle) is not None
            raise BackendError(f"Could not read the {what} of {handle.name}: {e}") from e
        except archive.UnsafeArchiveError as e:
            handle.unread = False  # a second copy would be refused as well
            raise BackendError(f"Cannot unpack the {what} of {handle.name}: {e}") from e
        except OSError as e:
            raise BackendError(f"Could not store the {what} of {handle.name} on this host: {e}") from e
        handle.unread = False
        self._release_collector(handle)

    @staticmethod
    def _retry[T](call: Callable[[], T]) -> T:
        """Make a call that is safe to repeat, again while the cluster does not answer, as often as `wait` does."""
        for _ in range(MAX_API_FAILURES - 1):
            try:
                return call()
            except KubeError as e:
                if e.status in REFUSED:
                    raise
                logger.debug(f"Trying again: {e}")
                time.sleep(POLL_SECONDS)
        return call()

    def _fetch(self, handle: KubernetesRun, directory: str, dest: Path) -> None:
        names = "."
        if directory == manifests.COLLECTOR_RESULTS:
            # The grade and the plugins' outcomes first, so that no amount of anything else in the results can cost
            # them. Only a run with plugins has the second.
            names = f"./result.json $(cd {directory} && ls ./plugins/results.json 2>/dev/null) ."
        script = f"tar -cf - -C {directory} {names} | base64"
        # Unpacked as it arrives, so that the limits of `unpack` end the transfer too: a sparse file costs the agent
        # nothing, and tar sends all of its zeros.
        stream = _Decoded(self.api.exec(handle.pod, manifests.COLLECTOR_CONTAINER, ["sh", "-c", script]))
        try:
            count = archive.unpack(io.BufferedReader(stream), dest)
        except (KubeError, archive.UnsafeArchiveError, OSError):
            raise
        except binascii.Error as e:
            raise BackendError(f"The results of {handle.name} arrived damaged: {e}") from e
        except Exception as e:  # tarfile.TarError: a truncated or damaged stream
            raise BackendError(f"The results of {handle.name} are not a valid archive: {e}") from e
        logger.info(f"Collected {count} files from {directory} of {handle.name}")

    def _release_collector(self, handle: KubernetesRun) -> None:
        """Let the collector exit, so the Job can finish."""
        try:
            _ = "".join(
                self.api.exec(handle.pod, manifests.COLLECTOR_CONTAINER, ["sh", "-c", f": > {manifests.DONE_FILE}"])
            )
        except KubeError as e:
            logger.debug(f"Could not release the collector of {handle.name}: {e}")

    # ==================== stopping ====================

    @override
    def stop(self, handle: RunHandle, grace: int = STOP_GRACE_SECONDS) -> None:
        assert isinstance(handle, KubernetesRun)
        handle.stopped = True
        handle.stop_again = None
        try:
            pod = self._pod(handle)
            state = _state(_status(pod, manifests.TASK_CONTAINER))[0] if pod else "waiting"
            if pod is not None and state == "terminated":
                return
            if pod is None or state == "waiting":
                # Nothing runs yet, and there is nothing to keep.
                self.api.delete("job", handle.name, grace_seconds=0)
                return
            # The entrypoint is the container's first process and cleans up on SIGTERM, as it does under `docker stop`.
            _ = "".join(self.api.exec(handle.pod, manifests.TASK_CONTAINER, ["sh", "-c", "kill -TERM 1"]))
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                time.sleep(min(POLL_SECONDS, 0.5))
                pod = self._pod(handle)
                if pod is None or _state(_status(pod, manifests.TASK_CONTAINER))[0] == "terminated":
                    return
            # A process cannot SIGKILL the first process of its container, so the pod goes, and its results with it.
            logger.warning(f"{handle.name} did not stop within {grace} seconds; deleting it")
            self.api.delete("job", handle.name, grace_seconds=0)
        except KubeError as e:
            logger.warning(f"Could not stop {handle.name}: {e}")
            if e.status not in REFUSED:
                handle.stop_again = grace

    @override
    def cleanup(self, handle: RunHandle) -> None:
        assert isinstance(handle, KubernetesRun)
        try:
            self._join_forwarder(handle)
        finally:  # a Ctrl+C during this wait must not leave the run without a word
            self._remove_or_leave(handle)

    def _remove_or_leave(self, handle: KubernetesRun) -> None:
        """Delete the run's objects, or say why they stay and how to remove them."""
        if handle.unread:
            logger.warning(
                f"Left the job {handle.name} in the cluster, because this host does not have all of its results. Until its "
                "time limit passes, copy them once the run has ended with "
                f"`kubectl {self._context_option()}exec -n {self.api.namespace} job/{handle.name} "
                f"-c {manifests.COLLECTOR_CONTAINER} -- "
                f"tar -cf - {manifests.COLLECTOR_RESULTS} {manifests.COLLECTOR_ARCHIVE} > {handle.run_id}.tar`, "
                f"then remove it with `ssebench runs remove {handle.run_id} --backend kubernetes`"
            )
            return
        if handle.keep and not handle.abandoned:
            try:
                pod = self._pod(handle)
                if pod is not None and _state(_status(pod, manifests.COLLECTOR_CONTAINER))[0] == "running":
                    self._release_collector(handle)
            except KubeError as e:
                logger.debug(f"Could not release the collector of {handle.name}: {e}")
            logger.info(
                f"Kept the job {handle.name}; remove it with "
                f"`kubectl delete job,secret,networkpolicy -n {self.api.namespace} -l {RUN_ID_LABEL}={handle.run_id}`"
            )
            return
        self._remove(handle)
        if handle.pod:
            forward.stop_forwards(self.api.namespace, handle.pod)

    # ==================== reaching a run ====================

    def _running_pod(self, handle: RunHandle) -> str:
        assert isinstance(handle, KubernetesRun)
        try:
            pod = self._pod(handle)
        except KubeError as e:
            raise BackendError(f"Could not find the pod of {handle.name}: {e}") from e
        if pod is None or _state(_status(pod, manifests.TASK_CONTAINER))[0] != "running":
            raise BackendError(f"The run {handle.run_id} is not running")
        return handle.pod

    @override
    def endpoint(self, handle: RunHandle, port: int) -> str:
        """A `kubectl port-forward` to the pod on a port of 127.0.0.1, which outlives this process and is reused.

        The run's network policy admits no ingress, so a Service or a pod address would not reach the run
        from anywhere; a forward goes through the API server and the kubelet, which the policy does not
        cover. It needs `kubectl` and the `pods/portforward` permission. It ends when the pod does, or
        when the run is removed.
        """
        pod = self._running_pod(handle)
        local = forward.forward(self.api.namespace, self.config.context, pod, port)
        return f"http://127.0.0.1:{local}"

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
        if env_names:
            # `kubectl exec` has no option that takes a value from the environment, and putting it in the
            # vector would show it in the process list.
            raise BackendError("The kubernetes backend cannot pass environment variables to a command")
        pod = self._running_pod(handle)
        inner = list(command)
        if workdir or user:
            script = f"cd {shlex.quote(workdir)} && " if workdir else ""
            script += "exec " + shlex.join(command)
            inner = ["sh", "-c", script]
            if user:
                inner = ["su", "-s", "/bin/sh", user, "-c", shlex.join(inner)]
        return [
            *forward.kubectl_base(self.api.namespace, self.config.context),
            "exec",
            *(["--stdin"] if stdin or tty else []),
            *(["--tty"] if tty else []),
            "--container",
            manifests.TASK_CONTAINER,
            pod,
            "--",
            *inner,
        ]

    # ==================== finding runs ====================

    @override
    def list_runs(self, labels: Mapping[str, str] | None = None) -> list[RunInfo]:
        wanted = dict(labels or {})
        selector = [f"{manifests.MANAGED_BY[0]}={manifests.MANAGED_BY[1]}"]
        # A label value that Kubernetes cannot hold is kept as an annotation, so it is matched here.
        client_side = {key: value for key, value in wanted.items() if not manifests.label_value(value)}
        selector += [f"{key}={value}" for key, value in wanted.items() if key not in client_side]
        try:
            jobs = self.api.find("job", ",".join(selector))
            pods = self.api.find("pod", ",".join(selector))
        except KubeError as e:
            raise BackendError(f"Could not list the runs: {e}") from e
        by_job: dict[str, list[dict[str, Any]]] = {}
        for pod in pods:
            by_job.setdefault(pod["metadata"].get("labels", {}).get("job-name", ""), []).append(pod)
        runs: list[RunInfo] = []
        for job in jobs:
            meta = job["metadata"]
            annotations = meta.get("annotations") or {}
            if any(annotations.get(key) != value for key, value in client_side.items()):
                continue
            newest = max(
                by_job.get(meta["name"], []), key=lambda p: p["metadata"].get("creationTimestamp", ""), default=None
            )
            runs.append(self._info(job, newest))
        return runs

    @staticmethod
    def _info(job: Mapping[str, Any], pod: Mapping[str, Any] | None) -> RunInfo:
        meta = job["metadata"]
        labels = {**(meta.get("annotations") or {}), **(meta.get("labels") or {})}
        run_id = labels.get(RUN_ID_LABEL, "")
        state: RunState = "created"
        exit_code: int | None = None
        if pod is not None:
            kind, detail = _state(_status(pod, manifests.TASK_CONTAINER))
            if kind == "running":
                state = "running"
            elif kind == "terminated":
                state, exit_code = "exited", int(detail.get("exitCode", 1))
            elif pod.get("status", {}).get("phase") in ("Succeeded", "Failed"):
                state = "exited"
        elif KubernetesBackend._failed_condition(job) is not None:
            state = "exited"
        containers = job["spec"]["template"]["spec"]["containers"]
        image = next((c["image"] for c in containers if c["name"] == manifests.TASK_CONTAINER), "")
        handle = KubernetesRun(
            run_id=run_id,
            name=meta["name"],
            pod=pod["metadata"]["name"] if pod else "",
        )
        return RunInfo(
            run_id=run_id,
            created_at=meta.get("creationTimestamp"),
            name=meta["name"],
            state=state,
            exit_code=exit_code,
            image=image,
            labels=labels,
            handle=handle,
        )
