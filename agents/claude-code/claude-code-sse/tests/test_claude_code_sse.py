"""The Claude Code wrapper's exit status."""

from __future__ import annotations

import asyncio
import errno
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

SUCCESS = {"type": "result", "subtype": "success", "is_error": False}


def load_wrapper(monkeypatch: pytest.MonkeyPatch, archive: Path) -> ModuleType:
    # sse.project reads the task from the daemon when it is imported.
    monkeypatch.setitem(sys.modules, "sse.project", ModuleType("sse.project"))
    # main.py is a script, not a package module, and other wrappers have a main.py too.
    spec = importlib.util.spec_from_file_location(
        "claude_code_sse_main", Path(__file__).parents[1] / "main.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module,
        "project",
        SimpleNamespace(source=archive, metadata=SimpleNamespace(id="task")),
        raising=False,
    )
    monkeypatch.setattr(module, "task_prompt", lambda: "Fix the bug.")
    return module


def fake_claude(tmp_path: Path, output: str, code: int) -> Path:
    """A `claude` that registers MCP servers, then prints `output` and exits with `code`."""
    claude = tmp_path / "claude"
    _ = claude.write_text(
        "#!/bin/sh\n"
        '[ "$1" = mcp ] && exit 0\n'
        "cat >/dev/null\n"
        f"printf '%s\\n' '{output}'\n"
        f"exit {code}\n"
    )
    claude.chmod(0o755)
    return claude


class ChunkedOutput:
    """A process's output stream that ends after `data`; reading on after the end fails the test."""

    def __init__(self, data: bytes) -> None:
        self.chunks: list[bytes] = [data, b""]

    async def read(self, size: int) -> bytes:
        if not self.chunks:
            pytest.fail("the wrapper read on after the end of the output")
        return self.chunks.pop(0)


@pytest.mark.parametrize(
    ("output", "code", "status", "exit_status"),
    [
        # Claude Code exits 1 without a turn when it cannot reach its model.
        ("", 1, "error", 1),
        ("", 0, "success", 0),
        (json.dumps(SUCCESS), 0, "success", 0),
        (
            json.dumps(
                {**SUCCESS, "subtype": "error_during_execution", "is_error": True}
            ),
            0,
            "error",
            1,
        ),
    ],
    ids=["exits-1", "exits-0", "result-success", "result-error"],
)
def test_the_wrapper_exits_non_zero_when_claude_code_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output: str,
    code: int,
    status: str,
    exit_status: int,
) -> None:
    for name, value in {
        "SSE_ARCHIVE": str(tmp_path),
        "SSE_MODEL_NAME": "m",
        "SSE_BASE_URL": "http://127.0.0.1:1",
        "SSE_API_KEY": "k",
        "CLAUDE": str(fake_claude(tmp_path, output, code)),
    }.items():
        monkeypatch.setenv(name, value)
    wrapper = load_wrapper(monkeypatch, tmp_path)

    assert asyncio.run(wrapper.main()) == exit_status
    complete = json.loads((tmp_path / "dialog.jsonl").read_text().splitlines()[-1])
    assert (complete["type"], complete["status"]) == ("complete", status)


def test_output_that_ends_inside_a_character_ends_the_wrapper(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrapper = load_wrapper(monkeypatch, tmp_path)
    dialog = wrapper.DialogWriter(str(tmp_path / "dialog.jsonl"))
    bad_line = b'{"type": "assistant", "message": null}\n'
    line = json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}}
    )
    # The last line stops after two of the three bytes of a euro sign.
    output = ChunkedOutput(bad_line + line.encode() + b"\n" + b"cut \xe2\x82")

    asyncio.run(wrapper.stream_output_with_dialog(output, "[STDOUT]", dialog))

    assert "[STDOUT] cut \N{REPLACEMENT CHARACTER}" in capsys.readouterr().out
    entries = (tmp_path / "dialog.jsonl").read_text().splitlines()
    assert [json.loads(entry)["type"] for entry in entries] == ["message"]


def test_a_claude_code_that_cannot_be_run_makes_the_wrapper_fail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SSE_ARCHIVE", str(tmp_path))
    for name in ("SSE_MODEL_NAME", "SSE_BASE_URL", "SSE_API_KEY"):
        monkeypatch.setenv(name, "x")
    claude = fake_claude(tmp_path, "", 0)
    monkeypatch.setenv("CLAUDE", str(claude))
    wrapper = load_wrapper(monkeypatch, tmp_path)
    # Registering the MCP server works; starting the session does not.
    real_exec = asyncio.create_subprocess_exec

    async def missing(*args: str, **kwargs: object) -> asyncio.subprocess.Process:
        if args[0] == str(claude):
            raise FileNotFoundError(args[0])
        return await real_exec(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(wrapper.asyncio, "create_subprocess_exec", missing)

    assert asyncio.run(wrapper.main()) == 1
    complete = json.loads((tmp_path / "dialog.jsonl").read_text().splitlines()[-1])
    assert complete["status"] == "error"


def response(
    message_id: str, *blocks: dict[str, object], parent: str | None = None
) -> list[dict[str, object]]:
    """A model response as Claude Code reports it: one event per content block, each with the same ID and usage."""
    usage = {
        "input_tokens": 100,
        "cache_read_input_tokens": 9000,
        "cache_creation_input_tokens": 500,
        "output_tokens": 1,
    }
    return [
        {
            "type": "assistant",
            "parent_tool_use_id": parent,
            "message": {"id": message_id, "content": [block], "usage": usage},
        }
        for block in blocks
    ]


SESSION = [
    *response(
        "msg_1",
        {"type": "thinking", "thinking": "Where is the bug?"},
        {"type": "text", "text": "Reading the code."},
        {"type": "tool_use", "id": "t1", "name": "Task", "input": {}},
    ),
    *response("msg_2", {"type": "text", "text": "Found it."}, parent="t1"),
    *response("msg_3", {"type": "text", "text": "Done."}),
]


@pytest.mark.parametrize(
    ("result", "tokens"),
    [
        (
            {
                **SUCCESS,
                "modelUsage": {
                    "m": {
                        "inputTokens": 300,
                        "cacheReadInputTokens": 27000,
                        "cacheCreationInputTokens": 1500,
                        "outputTokens": 2500,
                    }
                },
            },
            {"in": 28800, "out": 2500},
        ),
        # A session that crashed can report nothing: the input is known, the output is not.
        (
            {
                "type": "result",
                "subtype": "error_during_execution",
                "is_error": True,
                "modelUsage": {},
            },
            {"in": 28800, "out": 0},
        ),
    ],
    ids=["totals", "no-totals"],
)
def test_turns_and_tokens_count_each_response_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    result: dict[str, object],
    tokens: dict[str, int],
) -> None:
    wrapper = load_wrapper(monkeypatch, tmp_path)
    dialog = wrapper.DialogWriter(str(tmp_path / "dialog.jsonl"))

    for event in [*SESSION, result]:
        dialog.process_claude_event(event)

    entries = [
        json.loads(line)
        for line in (tmp_path / "dialog.jsonl").read_text().splitlines()
    ]
    assert [e["type"] for e in entries] == [
        "thinking",
        "message",
        "tool",
        "message",
        "message",
        "complete",
    ]
    # Two turns of the agent; the response in the subagent is not a third.
    assert entries[-1]["turns"] == 2
    assert entries[-1]["total_tokens"] == tokens
    assert not any("tokens" in entry for entry in entries)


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
    agent = tmp_path / "claude"
    _ = agent.write_text(
        "#!/bin/sh\n"
        '[ "$1" = mcp ] && exit 0\n'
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
        "CLAUDE": str(agent),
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
    wrapper = load_wrapper(monkeypatch, tmp_path)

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
