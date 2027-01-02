"""The OpenCode wrapper's wait for its own OpenCode server, and its exit status."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import socket
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import IO

import pytest


def load_wrapper(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    # sse.project reads the task from the daemon when it is imported; the wait needs none of it.
    monkeypatch.setitem(sys.modules, "sse.project", ModuleType("sse.project"))
    # main.py is a script, not a package module, and other wrappers have a main.py too.
    spec = importlib.util.spec_from_file_location(
        "opencode_sse_main", Path(__file__).parents[1] / "main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def wait_on_a_server_that_ignores_its_first_request(
    wrapper: ModuleType,
) -> tuple[bool, float, int]:
    """Run wait_ready against a server that, like OpenCode while it starts, accepts the
    first connection and never answers on it, then answers every later request."""
    connections = 0
    held: list[asyncio.StreamWriter] = []

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        nonlocal connections
        connections += 1
        _ = await reader.readuntil(b"\r\n\r\n")
        if connections == 1:
            held.append(writer)
            return
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n[]"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    client = wrapper.OpenCodeClient(directory="/src/project")
    client.client.base_url = f"http://127.0.0.1:{port}"
    start = time.monotonic()
    try:
        ready = await client.wait_ready(SimpleNamespace(returncode=None), timeout=30)
    finally:
        await client.client.aclose()
        for writer in held:
            writer.close()
        server.close()
    return ready, time.monotonic() - start, connections


def test_a_probe_the_server_never_answers_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The client loads a CA bundle when it is made, and a build sandbox (Nix) points
    # SSL_CERT_FILE at a file that is not there; the probe speaks plain HTTP.
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    wrapper = load_wrapper(monkeypatch)
    monkeypatch.setattr(wrapper, "READY_PROBE_TIMEOUT", 0.2)

    # The pause between probes would only slow the test down.
    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr(wrapper, "asyncio", SimpleNamespace(sleep=no_wait))
    ready, elapsed, connections = asyncio.run(
        wait_on_a_server_that_ignores_its_first_request(wrapper)
    )
    assert ready
    assert connections == 2
    assert elapsed < 10


@pytest.fixture
def run_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    for name, value in {
        "SSE_ARCHIVE": str(tmp_path),
        "SSE_MODEL_NAME": "m",
        "SSE_BASE_URL": "http://127.0.0.1:1",
        "SSE_API_KEY": "k",
    }.items():
        monkeypatch.setenv(name, value)
    return tmp_path


def test_a_server_that_never_starts_makes_the_wrapper_fail(
    monkeypatch: pytest.MonkeyPatch, run_env: Path
) -> None:
    wrapper = load_wrapper(monkeypatch)
    monkeypatch.setattr(
        wrapper,
        "project",
        SimpleNamespace(source=run_env, metadata=SimpleNamespace(id="task")),
        raising=False,
    )
    monkeypatch.setattr(wrapper, "task_prompt", lambda: "Fix the bug.")

    async def a_server_that_never_listens(
        cwd: str, config: dict[str, object], output: IO[bytes]
    ) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec("sleep", "60")

    monkeypatch.setattr(wrapper, "start_opencode_server", a_server_that_never_listens)
    monkeypatch.setattr(wrapper, "AGENT_URL", "http://127.0.0.1:1")
    wait_ready = wrapper.OpenCodeClient.wait_ready
    monkeypatch.setattr(
        wrapper.OpenCodeClient,
        "wait_ready",
        lambda self, server, timeout: wait_ready(self, server, timeout=1),
    )

    assert asyncio.run(wrapper.main()) == 1
    complete = json.loads((run_env / "dialog.jsonl").read_text().splitlines()[-1])
    assert complete["status"] == "error"
    assert complete["message"] == "Agent's OpenCode server did not start"
    assert complete["turns"] == 0


def test_a_server_that_ends_at_once_is_noticed_and_its_output_shown(
    monkeypatch: pytest.MonkeyPatch, run_env: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    opencode = run_env / "opencode"
    _ = opencode.write_text(
        '#!/bin/sh\necho "Error: Unexpected error" >&2\necho "$OPENCODE_DB is locked" >&2\nexit 3\n'
    )
    opencode.chmod(0o755)
    monkeypatch.setenv("PATH", f"{run_env}:{os.environ['PATH']}")
    wrapper = load_wrapper(monkeypatch)
    monkeypatch.setattr(
        wrapper,
        "project",
        SimpleNamespace(source=run_env, metadata=SimpleNamespace(id="task")),
        raising=False,
    )
    monkeypatch.setattr(wrapper, "task_prompt", lambda: "Fix the bug.")
    monkeypatch.setattr(wrapper, "AGENT_URL", "http://127.0.0.1:1")
    start = time.monotonic()

    assert asyncio.run(wrapper.main()) == 1

    assert time.monotonic() - start < 30
    error = capfd.readouterr().err
    assert "ended with code 3" in error
    assert "agent.db is locked" in error


# An `opencode` that serves one session: one finished turn, then the session's end if `idle`, then it is killed.
DYING_SERVER = """#!{python}
import json, os, signal, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

prompted = threading.Event()

class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.reply(b'{{"id": "s"}}')
        if self.path.endswith("/prompt_async"):
            prompted.set()

    def do_GET(self):
        if self.path != "/event":
            return self.reply(b"[]")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        prompted.wait()
        time.sleep(0.5)  # as a model would take; the wrapper ignores an idle session until its prompt is answered
        info = {{"id": "m", "sessionID": "s", "role": "assistant", "time": {{"completed": 1}}}}
        events = [{{"type": "message.updated", "properties": {{"info": info}}}}]
        if {idle}:
            events.append({{"type": "session.idle", "properties": {{"sessionID": "s"}}}})
        for event in events:
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\\n\\n")
        print("out of memory", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Handler).serve_forever()
"""


@pytest.mark.parametrize(
    ("idle", "status", "code"), [(False, "error", 1), (True, "success", 0)]
)
def test_a_server_that_dies_before_the_session_is_done_is_an_error(
    idle: bool,
    status: str,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    run_env: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    opencode = run_env / "opencode"
    _ = opencode.write_text(DYING_SERVER.format(python=sys.executable, idle=idle))
    opencode.chmod(0o755)
    monkeypatch.setenv("PATH", f"{run_env}:{os.environ['PATH']}")
    wrapper = load_wrapper(monkeypatch)
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    monkeypatch.setattr(wrapper, "AGENT_PORT", port)
    monkeypatch.setattr(wrapper, "AGENT_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(
        wrapper,
        "project",
        SimpleNamespace(source=run_env, metadata=SimpleNamespace(id="task")),
        raising=False,
    )
    monkeypatch.setattr(wrapper, "task_prompt", lambda: "Fix the bug.")

    assert asyncio.run(wrapper.main()) == code

    complete = json.loads((run_env / "dialog.jsonl").read_text().splitlines()[-1])
    assert (complete["status"], complete["turns"]) == (status, 1)
    if status == "error":
        assert complete["message"] == "Agent's OpenCode server ended with code -9"
        assert "out of memory" in capfd.readouterr().err


def test_the_agent_asks_nobody_and_has_no_web_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nobody answers in a run, so a question would hold it up until its time limit."""
    config = load_wrapper(monkeypatch).build_opencode_config("http://proxy", "m", "k")
    rules = config["permission"]
    assert next(iter(rules.items())) == ("*", "allow"), (
        "the last rule that matches wins"
    )
    assert {tool for tool, action in rules.items() if action == "deny"} == {
        "question",
        "webfetch",
        "websearch",
    }


@pytest.mark.parametrize(
    ("status", "code"),
    [("success", 0), ("timeout", 124), ("error", 1), (None, 1)],
)
def test_the_exit_status_follows_how_the_dialog_ended(
    monkeypatch: pytest.MonkeyPatch, run_env: Path, status: str | None, code: int
) -> None:
    dialog = load_wrapper(monkeypatch).DialogWriter()
    if status is not None:
        dialog.complete(status)
    dialog.close()
    assert dialog.exit_status() == code


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_a_dialog_on_a_full_disk_does_not_end_the_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "dialog.jsonl").symlink_to("/dev/full")
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))
    dialog = load_wrapper(monkeypatch).DialogWriter()

    dialog.prompt("Fix the bug.")
    assert "dialog: cannot write" in capfd.readouterr().err
    with open("/dev/full", "w", buffering=1) as full, monkeypatch.context() as patch:
        patch.setattr(sys, "stderr", full)
        dialog.complete("success")
        with suppress(OSError):
            full.close()
    dialog.close()

    assert dialog.exit_status() == 0
