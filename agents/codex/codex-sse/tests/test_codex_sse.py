"""The Codex wrapper's reading of the agent's output."""

from __future__ import annotations

import asyncio
import errno
import importlib.util
import json
import os
import subprocess
import sys
import tomllib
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


# Runs the wrapper's main.py as the container does, with a stand-in for the daemon's task.
RUN_WRAPPER = """
import runpy, sys, types
import sse.prompt
project = types.ModuleType("sse.project")
project.source = sys.argv[1]
project.metadata = types.SimpleNamespace(id="task")
sys.modules["sse.project"] = project
sse.prompt.task_prompt = lambda: "Fix the bug."
sys.path.insert(0, sys.argv[2])
runpy.run_path(sys.argv[2] + "/main.py", run_name="__main__")
"""


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize("dialog_too", [False, True])
def test_a_full_disk_does_not_stop_the_agent(tmp_path: Path, dialog_too: bool) -> None:
    # More than a pipe holds: the agent blocks when the wrapper stops reading.
    agent = tmp_path / "codex"
    _ = agent.write_text(
        "#!/bin/sh\n"
        "cat >/dev/null\n"
        "i=0; while [ $i -lt 4000 ]; do i=$((i+1)); "
        'echo "$i 0123456789012345678901234567890123456789012345678901234567890123456789"'
        " ; done\n"
        f"touch {tmp_path}/finished\n"
    )
    agent.chmod(0o755)
    archive = tmp_path / "archive"
    archive.mkdir()
    if dialog_too:
        (archive / "dialog.jsonl").symlink_to("/dev/full")
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "SSE_ARCHIVE": str(archive),
        "SSE_MODEL_NAME": "m",
        "SSE_BASE_URL": "http://localhost:9",
        "SSE_API_KEY": "k",
    }

    with open("/dev/full", "w") as full:
        wrapper = subprocess.run(
            [
                sys.executable,
                "-c",
                RUN_WRAPPER,
                str(tmp_path),
                str(Path(__file__).parents[1]),
            ],
            env=env,
            stdout=full,
            stderr=full,
            timeout=20,
        )

    assert (tmp_path / "finished").exists()
    assert wrapper.returncode == 0
    if not dialog_too:
        *_, last = (archive / "dialog.jsonl").read_text().splitlines()
        assert json.loads(last)["status"] == "success"


def test_the_log_says_that_lines_are_missing_once_there_is_space(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wrapper = load_wrapper(monkeypatch)

    class FullDisk:
        def write(self, text: str) -> int:
            raise OSError(errno.ENOSPC, "No space left on device")

        def flush(self) -> None: ...

    for _ in range(3):
        wrapper.say("lost", FullDisk())
    wrapper.say("written")
    wrapper.say("written too")

    assert capsys.readouterr().out == (
        "[wrapper] up to 3 lines of this log are missing: [Errno 28] No space left on device\n"
        "written\nwritten too\n"
    )


def test_codex_outlasts_answers_that_break_off_for_a_minute(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    wrapper = load_wrapper(monkeypatch)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    wrapper.generate_config("key", "http://litellm:4000", "m", "http://mcp")

    config = tomllib.loads((tmp_path / ".codex" / "config.toml").read_text())
    retries = config["model_providers"]["ssebench"]["stream_max_retries"]
    # Codex doubles the pause from 0.2 seconds and varies it by a tenth.
    assert 0.9 * sum(0.2 * 2**n for n in range(retries)) > 60
