"""The OpenCode server that `sse.ai` starts."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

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
