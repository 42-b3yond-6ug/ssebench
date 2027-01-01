"""The OpenCode wrapper's wait for its own OpenCode server, and its exit status."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import time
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
