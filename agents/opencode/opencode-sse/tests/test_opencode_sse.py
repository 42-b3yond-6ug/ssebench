"""The OpenCode wrapper's wait for its own OpenCode server."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from pathlib import Path
from types import ModuleType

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
        ready = await client.wait_ready(timeout=30)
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
    monkeypatch.setattr(wrapper, "READY_PROBE_TIMEOUT", 0.5)
    ready, elapsed, connections = asyncio.run(
        wait_on_a_server_that_ignores_its_first_request(wrapper)
    )
    assert ready
    assert connections == 2
    assert elapsed < 10
