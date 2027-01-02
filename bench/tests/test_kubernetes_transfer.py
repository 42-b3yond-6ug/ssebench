"""Reading a run's files out of the cluster: what an agent wrote decides how much there is to read."""

import base64
import json
import socket
import struct
import tarfile
import threading
import tracemalloc
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import override

import pytest

from ssebench.backends import BackendError
from ssebench.backends.kubernetes import KubernetesBackend, KubernetesConfig
from ssebench.backends.kubernetes.api import MAX_LINE_BYTES, KubeClient
from ssebench.backends.kubernetes.backend import _Written

from .fake_kube import FakeKube, terminated
from .test_kubernetes_backend import GRADE, make_spec

FRAME = 32 * 1024
FRAMES = 1024


class SparseFile(FakeKube):
    """The archive holds a sparse file of 20 GiB, of which tar sends the zeros; 64 MiB stand for them here."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: int = 0

    @override
    def exec(self, pod: str, container: str, command: list[str]) -> Iterator[str]:
        if "-C /archive " not in command[-1]:
            yield from super().exec(pod, container, command)
            return
        header = tarfile.TarInfo("sparse")
        header.size = 20 * 1024**3
        yield base64.b64encode(header.tobuf() + bytes(1024)).decode()
        for _ in range(FRAMES):
            self.sent += 1
            yield base64.b64encode(bytes(48 * 1024)).decode()


def test_a_sparse_file_in_the_archive_is_refused_before_its_zeros_arrive(tmp_path: Path) -> None:
    kube = SparseFile()
    kube.task = terminated(0)
    kube.volumes["/results"] = {"result.json": GRADE}
    backend = KubernetesBackend(KubernetesConfig(), api=kube)
    handle = backend.start(make_spec(tmp_path))
    run_dir = tmp_path / "run"
    (run_dir / "archive").mkdir(parents=True)

    with pytest.raises(BackendError, match="holds more than"):
        backend.collect_results(handle, run_dir)

    assert kube.sent < 10
    assert (run_dir / "result.json").read_bytes() == GRADE


def frame(channel: int, data: bytes) -> bytes:
    """A websocket frame with output of an exec channel: 1 is stdout, 3 the exit status."""
    return struct.pack(">BBHB", 0x82, 126, len(data) + 1, channel) + data


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> KubeClient:
    """The real client, for a cluster that no test connects to."""
    kubeconfig = {
        "current-context": "test",
        "contexts": [{"name": "test", "context": {"cluster": "test", "user": "test"}}],
        "clusters": [{"name": "test", "cluster": {"server": "http://cluster.invalid"}}],
        "users": [{"name": "test", "user": {}}],
    }
    path = tmp_path / "kubeconfig"
    _ = path.write_text(json.dumps(kubeconfig))
    # The package reads KUBECONFIG only when it is first imported.
    monkeypatch.setattr("kubernetes.config.kube_config.KUBE_CONFIG_DEFAULT_LOCATION", str(path))
    return KubeClient()


def test_the_output_of_an_exec_is_not_held_in_memory(client: KubeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the real package, and a command that writes faster than its output is read."""
    import websocket

    ours, theirs = socket.socketpair()

    def connected(*_: object) -> websocket.WebSocket:
        connection = websocket.WebSocket()
        connection.sock, connection.connected = ours, True
        return connection

    def send() -> None:
        for _ in range(FRAMES):
            theirs.sendall(frame(1, b"A" * FRAME))
        theirs.sendall(frame(3, b'{"status": "Success"}') + b"\x88\x02\x03\xe8")

    monkeypatch.setattr("kubernetes.stream.ws_client.create_websocket", connected)
    sender = threading.Thread(target=send, daemon=True)
    tracemalloc.start()
    try:
        sender.start()
        received = sum(len(chunk) for chunk in client.exec("p", "collector", ["sh", "-c", "tar"]))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
        theirs.close()

    assert received == FRAME * FRAMES
    assert peak < received / 8


def test_a_log_line_without_an_end_is_cut(client: KubeClient, monkeypatch: pytest.MonkeyPatch) -> None:
    class Response:
        def stream(self, size: int) -> Iterator[bytes]:
            yield b"first\nsec"
            yield b"ond\n\n"
            for _ in range(4096):
                yield b"x" * size
            yield b"\nla"
            yield b"st"

        def release_conn(self) -> None:
            pass

    def read_log(*_: object, **__: object) -> Response:
        return Response()

    monkeypatch.setattr("kubernetes.client.CoreV1Api.read_namespaced_pod_log", read_log)
    first, second, empty, long, last = client.pod_log("p", "task")

    assert (first, second, empty, last) == ("first", "second", "", "last")
    assert long == "x" * MAX_LINE_BYTES


def test_a_fast_log_is_not_held_in_memory_to_resume_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Written, "MAX_LINES", 100)
    start = datetime.now(UTC)

    def stream(first: int, last: int) -> Iterator[str]:
        for i in range(first, last):
            yield f"{(start + timedelta(milliseconds=i)).isoformat()} {i:06d}" + "x" * 100_000

    written = _Written()
    tracemalloc.start()
    try:
        assert None not in written.rest(stream(0, 500))
        held, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert held < 1_000_000
    # What was dropped counts as written too, so a stream that starts before it repeats no line.
    again = [line and line[:6] for line in written.rest(stream(390, 502))]
    assert again == [None] * 110 + ["000500", "000501"]
