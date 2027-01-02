"""The few Kubernetes API calls the backend makes, behind one interface.

Objects are plain dictionaries in the API's own (camelCase) form. The backend depends on `KubeApi` only, so
its tests use an in-memory cluster; `KubeClient` is the implementation on the official `kubernetes` client,
which is an optional dependency (`pip install 'ssebench[kubernetes]'`) and imported when a client is made.
"""

import http.client
import json
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Final, Literal, Protocol

logger = logging.getLogger(__name__)

Kind = Literal["job", "pod", "secret", "networkpolicy"]

CONNECT_SECONDS = 10.0
"""How long a connection to the API server may take."""
ANSWER_SECONDS = 30.0
"""How long the API server may take to answer a call."""
FOLLOW_SECONDS = 3600.0
"""How long a followed log may be silent before it is opened again; an agent can think for long."""
PATIENT_SECONDS = 7 * 24 * 3600.0
"""The same for a log that a person follows: a kept run is silent for good. The client takes no "never" here."""
SILENCE_SECONDS = 60.0
"""How long a command in a container may print nothing. Those of the backend end at once or print all the time."""

INSTALL_HINT: Final = "The Kubernetes backend needs the kubernetes client: pip install 'ssebench[kubernetes]'"


class KubeError(RuntimeError):
    """A call to the Kubernetes API failed. The message is the API's own and carries no object content."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class KubeApi(Protocol):
    """What the backend needs from a cluster, in one namespace."""

    namespace: str

    def create(self, kind: Kind, body: Mapping[str, Any]) -> dict[str, Any]:
        """Create an object. A name that is taken raises `KubeError` with status 409."""
        ...

    def read(self, kind: Kind, name: str) -> dict[str, Any] | None:
        """The object, or None if it does not exist."""
        ...

    def find(self, kind: Kind, label_selector: str = "") -> list[dict[str, Any]]:
        """The objects that match `label_selector`, in the API's list order."""
        ...

    def patch(self, kind: Kind, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """Merge `body` into the object and return the object."""
        ...

    def delete(self, kind: Kind, name: str, *, grace_seconds: int | None = None) -> None:
        """Delete the object, with its dependents in the background; one that does not exist is not an error."""
        ...

    def pod_log(
        self,
        pod: str,
        container: str,
        *,
        follow: bool = False,
        timestamps: bool = False,
        since_seconds: int | None = None,
        patient: bool = False,
    ) -> Iterator[str]:
        """The lines of a container's output, without their line ends. With `timestamps`, each line starts with
        an RFC 3339 timestamp and a space. `since_seconds` skips what is older than that. A followed
        log that is silent for an hour ends with a `KubeError`, unless the caller is `patient`."""
        ...

    def exec(self, pod: str, container: str, command: list[str]) -> Iterator[str]:
        """Run `command` in a container and yield its standard output as text as it arrives.

        Raises `KubeError` when the command exits with a status other than 0.
        """
        ...


def _message(e: Exception) -> str:
    """The API's message of a failed call. The body is parsed rather than passed on whole."""
    body = getattr(e, "body", None)
    if body:
        try:
            parsed = json.loads(body)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict) and parsed.get("message"):
            return str(parsed["message"])
    return str(getattr(e, "reason", "") or e.__class__.__name__)


MAX_LINE_BYTES: Final = 1024 * 1024
"""How much of a log line is kept. The agent's output is in the log, and need not hold a line break."""


def _within[T](seconds: float, call: Callable[[], T]) -> T:
    """The result of `call`, or `TimeoutError` after `seconds`, for a call that has no time limit of its own.

    A call that is given up goes on in its thread, which does not keep the process from ending.
    """
    result: list[T] = []
    error: list[BaseException] = []

    def run() -> None:
        try:
            result.append(call())
        except BaseException as e:
            error.append(e)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    if error:
        raise error[0]
    if not result:
        raise TimeoutError(f"no answer within {seconds:.0f} seconds")
    return result[0]


class KubeClient:
    """`KubeApi` on the official Python client, with a kubeconfig or the pod's own service account."""

    def __init__(self, namespace: str = "", context: str | None = None) -> None:
        try:
            import urllib3
            import websocket
            from kubernetes import client, config
            from kubernetes.config import kube_config
        except ImportError as e:
            raise KubeError(INSTALL_HINT) from e
        # The package passes on what its HTTP and websocket libraries raise, and neither derives from OSError.
        self._lost = (
            OSError,
            http.client.HTTPException,
            urllib3.exceptions.HTTPError,
            websocket.WebSocketException,
        )
        try:
            config.load_kube_config(context=context)
            # Not `list_kube_config_contexts`, which needs a valid current context even when another one is named.
            files: Any = kube_config.KubeConfigMerger(kube_config.KUBE_CONFIG_DEFAULT_LOCATION).config
            used: Any = kube_config.KubeConfigLoader(files, active_context=context).current_context
            configured = (used.get("context") or {}).get("namespace", "")
        except config.ConfigException as e:
            if context is not None:
                raise KubeError(f"Cannot use the Kubernetes context {context}: {e}") from e
            try:
                config.load_incluster_config()
            except config.ConfigException as e:
                raise KubeError(f"No Kubernetes cluster to use: no kubeconfig, and not in a cluster ({e})") from e
            configured = self._pod_namespace()
        self._client = client
        self._configuration = client.Configuration.get_default_copy()
        # Nothing but the callers repeats a call that got no answer, or one would take several times its limit.
        self._configuration.retries = urllib3.Retry(3, read=0)
        # A followed log may be quiet for long. This ends one whose other side is gone.
        self._configuration.keep_alive = True
        api = client.ApiClient(self._configuration)
        self._batch = client.BatchV1Api(api)
        self._core = client.CoreV1Api(api)
        self._networking = client.NetworkingV1Api(api)
        self.namespace = namespace or configured or "default"

    @staticmethod
    def _pod_namespace() -> str:
        from ssebench.backends.kubernetes.config import NAMESPACE_FILE

        try:
            with open(NAMESPACE_FILE) as f:
                return f.read().strip()
        except OSError:
            return ""

    def _api(self, kind: Kind) -> tuple[Any, str]:
        """The client and the suffix of its calls for `kind`."""
        match kind:
            case "job":
                return self._batch, "namespaced_job"
            case "pod":
                return self._core, "namespaced_pod"
            case "secret":
                return self._core, "namespaced_secret"
            case "networkpolicy":
                return self._networking, "namespaced_network_policy"

    def _call(self, kind: Kind, verb: str, *args: Any, **kwargs: Any) -> Any:
        api, suffix = self._api(kind)
        try:
            return getattr(api, f"{verb}_{suffix}")(*args, _request_timeout=(CONNECT_SECONDS, ANSWER_SECONDS), **kwargs)
        except self._client.ApiException as e:
            raise KubeError(f"{verb} {kind} failed: {_message(e)}", e.status) from e
        except self._lost as e:
            raise KubeError(f"{verb} {kind} failed: {e}") from e

    def _dict(self, obj: Any) -> dict[str, Any]:
        result: Any = self._client.ApiClient().sanitize_for_serialization(obj)
        return dict(result)

    def create(self, kind: Kind, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._dict(self._call(kind, "create", self.namespace, dict(body)))

    def read(self, kind: Kind, name: str) -> dict[str, Any] | None:
        try:
            return self._dict(self._call(kind, "read", name, self.namespace))
        except KubeError as e:
            if e.status == 404:
                return None
            raise

    def find(self, kind: Kind, label_selector: str = "") -> list[dict[str, Any]]:
        result = self._dict(self._call(kind, "list", self.namespace, label_selector=label_selector))
        return list(result.get("items") or [])

    def patch(self, kind: Kind, name: str, body: Mapping[str, Any]) -> dict[str, Any]:
        return self._dict(self._call(kind, "patch", name, self.namespace, dict(body)))

    def delete(self, kind: Kind, name: str, *, grace_seconds: int | None = None) -> None:
        options: dict[str, Any] = {"propagation_policy": "Background"}
        if grace_seconds is not None:
            options["grace_period_seconds"] = grace_seconds
        try:
            _ = self._call(kind, "delete", name, self.namespace, **options)
        except KubeError as e:
            if e.status != 404:
                raise

    def pod_log(
        self,
        pod: str,
        container: str,
        *,
        follow: bool = False,
        timestamps: bool = False,
        since_seconds: int | None = None,
        patient: bool = False,
    ) -> Iterator[str]:
        quiet = PATIENT_SECONDS if patient else FOLLOW_SECONDS
        options: dict[str, Any] = {
            "container": container,
            "follow": follow,
            "timestamps": timestamps,
            "_request_timeout": (CONNECT_SECONDS, quiet if follow else ANSWER_SECONDS),
        }
        if since_seconds:
            options["since_seconds"] = since_seconds
        try:
            response: Any = self._core.read_namespaced_pod_log(pod, self.namespace, _preload_content=False, **options)
        except self._client.ApiException as e:
            raise KubeError(f"reading the log of {pod} failed: {_message(e)}", e.status) from e
        except self._lost as e:
            raise KubeError(f"reading the log of {pod} failed: {e}") from e
        pending = bytearray()
        try:
            for chunk in response.stream(8192):
                first, *rest = chunk.split(b"\n")
                pending += first[: MAX_LINE_BYTES - len(pending)]
                for part in rest:
                    yield pending.decode(errors="replace")
                    pending = bytearray(part)
            if pending:
                yield pending.decode(errors="replace")
        except self._lost as e:
            raise KubeError(f"reading the log of {pod} failed: {e}") from e
        finally:
            response.release_conn()

    def exec(self, pod: str, container: str, command: list[str]) -> Iterator[str]:
        from kubernetes.stream import stream, ws_client

        # `stream` replaces a method of the API client while it connects, so that client cannot be a shared one.
        core = self._client.CoreV1Api(self._client.ApiClient(self._configuration))
        try:
            channel = _within(
                ANSWER_SECONDS,
                lambda: stream(
                    core.connect_get_namespaced_pod_exec,
                    pod,
                    self.namespace,
                    container=container,
                    command=command,
                    stdin=False,
                    stdout=True,
                    stderr=True,
                    tty=False,
                    _preload_content=False,
                ),
            )
        except TimeoutError as e:
            raise KubeError(f"exec in {pod} failed: {e}") from e
        except self._client.ApiException as e:
            # The package gives every failure to open the channel the status 0. A refusal is in its cause.
            status = e.status or getattr(e.__context__, "status_code", None)
            raise KubeError(f"exec in {pod} failed: {_message(e)}", status) from e
        # The package keeps a copy of all the output, and an update reads for as long as more has arrived. Both hold
        # the whole output of a fast command, so drop the copy and read one frame for each update.
        channel._all = ws_client._IgnoredIO()
        channel._frames_immediately_available = lambda: False
        errors = ""
        try:
            channel.sock.settimeout(ANSWER_SECONDS)
            heard = time.monotonic()
            while channel.is_open():
                channel.update(timeout=1)
                out, err = channel.peek_stdout(), channel.peek_stderr()
                if out:
                    yield channel.read_stdout()
                if err:
                    errors = (errors + channel.read_stderr())[-2000:]
                if out or err:
                    heard = time.monotonic()
                elif time.monotonic() - heard > SILENCE_SECONDS:
                    raise KubeError(f"exec in {pod} failed: no output for {SILENCE_SECONDS:.0f} seconds")
            while channel.peek_stdout():
                yield channel.read_stdout()
            status = self._exit_status(channel)
        except self._lost as e:
            raise KubeError(f"exec in {pod} failed: {e}") from e
        finally:
            channel.close()
        if status is None:
            raise KubeError(f"exec in {pod} failed: the connection ended before the command did")
        if status != 0:
            raise KubeError(f"`{' '.join(command[:3])}` in {pod} exited with status {status}: {errors.strip()}")

    @staticmethod
    def _exit_status(channel: Any) -> int | None:
        """The exit status of a closed exec channel, or None if the API server sent none."""
        try:
            return channel.returncode
        except (TypeError, KeyError, IndexError, ValueError):
            return None
