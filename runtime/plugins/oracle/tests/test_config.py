"""The review's agent works in a copy of the graded project, as a user that cannot reach the grade."""

from __future__ import annotations

import asyncio
import importlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


class FakeAgent:
    def __init__(self, directory: str, config: dict[str, Any], user: str | None = None) -> None:
        self.directory, self.config, self.user = directory, config, user

    async def __aenter__(self) -> FakeAgent:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None


def test_the_agent_gets_a_copy_of_the_project_and_an_unprivileged_user(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Other wrappers and plugins have a config.py too, so this one must not stay behind for their tests.
    monkeypatch.delitem(sys.modules, "config", raising=False)
    config = importlib.import_module("config")
    del sys.modules["config"]
    graded = tmp_path / "graded"
    (graded / ".git").mkdir(parents=True)
    (graded / "main.c").write_text("fixed")
    (graded / "link").symlink_to("/ssebench/diffs/patch.diff")
    owners: list[list[str]] = []
    real_run = subprocess.run

    def run(command: list[str], *, check: bool) -> None:
        if command[0] == "chown":
            owners.append(command)
        else:
            _ = real_run(command, check=check)

    monkeypatch.setenv("SSE_REPO_PATH", str(graded))
    monkeypatch.setattr(config, "build_opencode_config", dict)
    monkeypatch.setattr(config, "OpenCodeAgent", FakeAgent)
    monkeypatch.setattr(subprocess, "run", run)

    async def review() -> Path:
        async with config.make_opencode_agent() as agent:
            copy = Path(agent.directory)
            assert agent.user == "sse-runner"
            assert sorted(os.listdir(copy)) == ["link", "main.c"]
            assert (copy / "link").is_symlink()
            [chown] = owners
            assert chown[:3] == ["chown", "-hR", "sse-runner:"] and copy.is_relative_to(chown[3])
            return copy

    assert not asyncio.run(review()).exists()
