"""The OpenCode server that `sse.ai` starts."""

from __future__ import annotations

import asyncio
import json
import os
import pwd
from pathlib import Path
from typing import Any

import pytest

from sse.ai import OpenCodeAgent


def test_each_server_has_a_database_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A build sandbox (Nix) points these at a file that is not there.
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)
    opencode = tmp_path / "opencode"
    _ = opencode.write_text(
        f'#!/bin/sh\necho "${{OPENCODE_DB-unset}}" >> {tmp_path}/databases\nexit 1\n'
    )
    opencode.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    for port in (1, 2):
        with pytest.raises(RuntimeError, match="exited prematurely"):
            asyncio.run(OpenCodeAgent(str(tmp_path), {}, port=port).start())

    databases = (tmp_path / "databases").read_text().split()
    assert databases == ["port-1.db", "port-2.db"]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The options that the server is started with, by an agent that gets no further."""
    options: dict[str, Any] = {}

    async def create(*command: str, **kwargs: Any) -> None:
        options.update(
            kwargs,
            home=Path(kwargs["env"]["HOME"]),
            home_exists=Path(kwargs["env"]["HOME"]).is_dir(),
        )
        raise FileNotFoundError("opencode")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    monkeypatch.setenv("SSE_API_KEY", "sk-run")
    return options


def start(agent: OpenCodeAgent) -> None:
    with pytest.raises(FileNotFoundError):
        asyncio.run(agent.start())


def test_the_server_ignores_the_configuration_in_the_directory(
    started: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    start(OpenCodeAgent("/src", config={"model": "m"}))
    assert started["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert started["env"]["OPENCODE_DISABLE_EXTERNAL_SKILLS"] == "1"
    assert json.loads(started["env"]["OPENCODE_CONFIG_CONTENT"]) == {"model": "m"}
    assert started["env"]["SSE_API_KEY"] == "sk-run"
    assert "user" not in started

    monkeypatch.setenv("OPENCODE_DISABLE_PROJECT_CONFIG", "0")
    start(OpenCodeAgent("/src", config={}))
    assert started["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"] == "0"


def test_the_server_runs_as_another_user_without_the_environment(
    started: dict[str, Any],
) -> None:
    me = pwd.getpwuid(os.getuid())

    start(OpenCodeAgent("/src", config={}, user=me.pw_name))

    assert (started["user"], started["group"], started["extra_groups"]) == (
        me.pw_uid,
        me.pw_gid,
        [],
    )
    assert set(started["env"]) == {
        "HOME",
        "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_DB",
        "OPENCODE_DISABLE_EXTERNAL_SKILLS",
        "OPENCODE_DISABLE_PROJECT_CONFIG",
        "PATH",
        "TMPDIR",
    }
    assert started["env"]["TMPDIR"] == str(started["home"])
    assert started["home_exists"] and not started["home"].exists()
