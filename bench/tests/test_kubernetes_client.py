"""The Kubernetes client, with the real `kubernetes` package against a server on localhost that drops connections."""

import base64
import hashlib
import json
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, override

import pytest

from ssebench.backends.kubernetes import api as api_module
from ssebench.backends.kubernetes.api import KubeClient, KubeError

CLOSE = b"\x88\x02\x03\xe8"
"""A websocket close frame, with the status for a normal closure."""


def frame(channel: int, text: str) -> bytes:
    """A short websocket frame with output of an exec channel: 1 is stdout, 3 the exit status."""
    return struct.pack("BBB", 0x82, len(text) + 1, channel) + text.encode()


class Cluster(HTTPServer):
    """Answers an exec with `frames`, or refuses it with the status `refuse`, and then closes the connection, and a
    log request with a line that is cut off."""

    frames: bytes = b""
    refuse: int | None = None
    hang: threading.Event | None = None
    """Keeps an exec's connection open until it is set."""


class Handler(BaseHTTPRequestHandler):
    server: Cluster  # pyright: ignore[reportIncompatibleVariableOverride]

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        if "/log" in self.path:
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            _ = self.wfile.write(b"7\r\na line\n\r\n")
            return
        if self.server.refuse is not None:
            self.send_response(self.server.refuse)
            self.end_headers()
            return
        key = self.headers["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
        self.send_header("Sec-WebSocket-Protocol", "v4.channel.k8s.io")
        self.end_headers()
        _ = self.wfile.write(self.server.frames)
        if self.server.hang is not None:
            self.wfile.flush()
            _ = self.server.hang.wait(10)


@pytest.fixture
def connect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[int], KubeClient]:
    """A client for a cluster on a port of localhost."""

    def connect(port: int) -> KubeClient:
        path = tmp_path / "kubeconfig"
        _ = path.write_text(
            json.dumps(
                {
                    "current-context": "test",
                    "contexts": [{"name": "test", "context": {"cluster": "test", "user": "test"}}],
                    "clusters": [{"name": "test", "cluster": {"server": f"http://127.0.0.1:{port}"}}],
                    "users": [{"name": "test", "user": {}}],
                }
            )
        )
        # The package reads KUBECONFIG only when it is first imported.
        monkeypatch.setattr("kubernetes.config.kube_config.KUBE_CONFIG_DEFAULT_LOCATION", str(path))
        return KubeClient()

    return connect


@pytest.fixture
def cluster() -> Iterator[Cluster]:
    server = Cluster(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_a_cluster_that_refuses_connections_is_a_kube_error(connect: Callable[[int], KubeClient]) -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        client = connect(unused.getsockname()[1])

        with pytest.raises(KubeError, match="list pod failed"):
            _ = client.find("pod")
        with pytest.raises(KubeError, match="reading the log of p failed"):
            _ = list(client.pod_log("p", "task"))


def test_a_log_that_is_cut_off_is_a_kube_error(cluster: Cluster, connect: Callable[[int], KubeClient]) -> None:
    lines = connect(cluster.server_port).pod_log("p", "task")

    assert next(lines) == "a line"
    with pytest.raises(KubeError, match="reading the log of p failed"):
        _ = next(lines)


@pytest.mark.parametrize(
    "frames",
    [frame(1, "output"), frame(1, "output") + CLOSE, frame(1, "output") + frame(3, '{"status": "Failure"}') + CLOSE],
    ids=["dropped", "closed-without-a-status", "status-without-an-exit-code"],
)
def test_an_exec_that_ends_without_an_exit_status_is_a_kube_error(
    frames: bytes, cluster: Cluster, connect: Callable[[int], KubeClient]
) -> None:
    cluster.frames = frames

    with pytest.raises(KubeError, match="exec in p"):
        _ = list(connect(cluster.server_port).exec("p", "collector", ["sh", "-c", "tar"]))


def test_an_exec_yields_its_output_and_ends_with_status_0(
    cluster: Cluster, connect: Callable[[int], KubeClient]
) -> None:
    cluster.frames = frame(1, "output") + frame(3, '{"status": "Success"}') + CLOSE

    assert "".join(connect(cluster.server_port).exec("p", "collector", ["sh", "-c", "tar"])) == "output"


def test_a_refused_exec_has_the_status_of_the_refusal(cluster: Cluster, connect: Callable[[int], KubeClient]) -> None:
    cluster.refuse = 403

    with pytest.raises(KubeError, match="403") as refused:
        _ = list(connect(cluster.server_port).exec("p", "collector", ["sh", "-c", "tar"]))

    assert refused.value.status == 403


@pytest.fixture
def silent(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The port of a server that accepts connections and never answers, with the time limits cut short."""
    monkeypatch.setattr(api_module, "ANSWER_SECONDS", 0.3)
    monkeypatch.setattr(api_module, "FOLLOW_SECONDS", 0.3)
    monkeypatch.setattr(api_module, "SILENCE_SECONDS", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield server.getsockname()[1]


CALLS: dict[str, Callable[[KubeClient], object]] = {
    "find": lambda client: client.find("pod"),
    "delete": lambda client: client.delete("job", "j"),
    "log": lambda client: list(client.pod_log("p", "task")),
    "followed log": lambda client: list(client.pod_log("p", "task", follow=True)),
    "exec": lambda client: list(client.exec("p", "collector", ["sh", "-c", "tar"])),
}


def fails_in_time(call: Callable[[], object]) -> KubeError:
    """The `KubeError` that `call` raises within 5 seconds."""
    raised: list[BaseException] = []

    def run() -> None:
        try:
            _ = call()
        except BaseException as e:
            raised.append(e)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "the call still waits"
    assert len(raised) == 1 and isinstance(raised[0], KubeError), raised
    return raised[0]


@pytest.mark.parametrize("name", list(CALLS))
def test_a_server_that_never_answers_is_a_kube_error(
    name: str, silent: int, connect: Callable[[int], KubeClient]
) -> None:
    client = connect(silent)

    _ = fails_in_time(lambda: CALLS[name](client))


def test_an_exec_that_goes_silent_is_a_kube_error(
    cluster: Cluster, connect: Callable[[int], KubeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_module, "SILENCE_SECONDS", 0.3)
    cluster.frames, cluster.hang = frame(1, "output"), threading.Event()
    client = connect(cluster.server_port)

    error = fails_in_time(lambda: list(client.exec("p", "collector", ["sh", "-c", "tar"])))
    cluster.hang.set()

    assert "no output for" in str(error)


@pytest.fixture
def quiet_log(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The port of a server whose log is silent between two lines for longer than a followed log may be."""
    monkeypatch.setattr(api_module, "FOLLOW_SECONDS", 0.2)

    def answer(server: socket.socket) -> None:
        connection, _ = server.accept()
        with connection:
            _ = connection.recv(65536)
            connection.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nfirst\n")
            time.sleep(0.8)
            connection.sendall(b"second\n")

    with socket.create_server(("127.0.0.1", 0)) as server:
        thread = threading.Thread(target=answer, args=(server,), daemon=True)
        thread.start()
        yield server.getsockname()[1]
        thread.join(5)


def test_a_log_that_a_person_follows_may_be_silent(quiet_log: int, connect: Callable[[int], KubeClient]) -> None:
    assert list(connect(quiet_log).pod_log("p", "task", follow=True, patient=True)) == ["first", "second"]


def test_a_followed_log_that_is_silent_too_long_ends(quiet_log: int, connect: Callable[[int], KubeClient]) -> None:
    with pytest.raises(KubeError, match="timed out"):
        _ = list(connect(quiet_log).pod_log("p", "task", follow=True))


def test_a_call_without_an_answer_is_made_once(
    connect: Callable[[int], KubeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_module, "ANSWER_SECONDS", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as server:
        with pytest.raises(KubeError):
            _ = connect(server.getsockname()[1]).find("pod")

        server.settimeout(0.2)
        server.accept()[0].close()
        with pytest.raises(TimeoutError):
            _ = server.accept()


def test_a_connection_whose_other_side_is_gone_is_noticed(
    connect: Callable[[int], KubeClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    options: list[tuple[int, int]] = []

    class Recorder(socket.socket):
        @override
        def setsockopt(self, *args: Any) -> None:
            options.append(args[:2])
            super().setsockopt(*args)

    monkeypatch.setattr(api_module, "ANSWER_SECONDS", 0.2)
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(socket, "socket", Recorder)
        with pytest.raises(KubeError):
            _ = connect(server.getsockname()[1]).find("pod")

    assert (socket.SOL_SOCKET, socket.SO_KEEPALIVE) in options
