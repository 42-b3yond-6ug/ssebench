"""The Codex wrapper's reading of the agent's output."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


def load_wrapper(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    # sse.project reads the task from the daemon when it is imported.
    monkeypatch.setitem(sys.modules, "sse.project", ModuleType("sse.project"))
    # main.py is a script that imports its neighbours; other wrappers have a main.py too.
    source = Path(__file__).parents[1]
    monkeypatch.syspath_prepend(str(source))
    spec = importlib.util.spec_from_file_location("codex_sse_main", source / "main.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ChunkedOutput:
    """A process's output stream that ends after `data`; reading on after the end fails the test."""

    def __init__(self, data: bytes) -> None:
        self.chunks: list[bytes] = [data, b""]

    async def read(self, size: int) -> bytes:
        if not self.chunks:
            pytest.fail("the wrapper read on after the end of the output")
        return self.chunks.pop(0)


def test_output_that_ends_inside_a_character_ends_the_wrapper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrapper = load_wrapper(monkeypatch)
    dialog = wrapper.DialogWriter(str(tmp_path / "dialog.jsonl"))
    line = json.dumps(
        {"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}}
    )
    # The last line stops after two of the three bytes of a euro sign.
    output = ChunkedOutput(line.encode() + b"\n" + b"cut \xe2\x82")

    asyncio.run(wrapper.stream_output(output, "[STDOUT]", dialog))

    assert "[STDOUT] cut \N{REPLACEMENT CHARACTER}" in capsys.readouterr().out
    entries = (tmp_path / "dialog.jsonl").read_text().splitlines()
    assert [json.loads(entry)["type"] for entry in entries] == ["message"]
