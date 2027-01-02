"""The pi wrapper's conversion of pi's events and its model configuration."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from contextlib import suppress
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from pi_config import (
    GENERIC_PROFILE,
    LIMITS_FILE,
    catalog_entry,
    max_calls,
    model_limits,
    models_config,
    write_config,
)
from pi_dialog import PiDialog


def entries(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def assistant(
    content: list[dict[str, Any]], stop: str = "stop", **extra: Any
) -> dict[str, Any]:
    usage = {
        "input": 10,
        "output": 5,
        "cacheRead": 90,
        "cacheWrite": 0,
        "cost": {"total": 0.25},
    }
    message = {
        "role": "assistant",
        "content": content,
        "usage": usage,
        "stopReason": stop,
        **extra,
    }
    return {"type": "message_end", "message": message}


def test_a_session_becomes_dialog_entries(tmp_path: Path) -> None:
    path = tmp_path / "dialog.jsonl"
    dialog = PiDialog(path)
    events = [
        {"type": "message_end", "message": {"role": "user", "content": "the prompt"}},
        assistant(
            [
                {"type": "thinking", "thinking": "Look at the parser."},
                {"type": "text", "text": "Reading it."},
                {"type": "toolCall", "id": "t1", "name": "read", "arguments": {}},
            ],
            stop="toolUse",
        ),
        {
            "type": "tool_execution_start",
            "toolCallId": "t1",
            "toolName": "read",
            "args": {"path": "a.c"},
        },
        {
            "type": "tool_execution_end",
            "toolCallId": "t1",
            "toolName": "read",
            "result": {"content": [{"type": "text", "text": "int main;"}]},
            "isError": False,
        },
        {"type": "turn_end"},
        {
            "type": "tool_execution_start",
            "toolCallId": "t2",
            "toolName": "mcp__ssebench__test_patch",
            "args": {},
        },
        {
            "type": "tool_execution_end",
            "toolCallId": "t2",
            "toolName": "mcp__ssebench__test_patch",
            "result": {"content": [{"type": "text", "text": "FAILED"}]},
            "isError": True,
        },
        {"type": "turn_end"},
        {"type": "tool_execution_start", "toolCallId": "t3", "toolName": "bash"},
    ]
    for event in events:
        dialog.handle(event)
    dialog.complete("success")
    dialog.close()

    written = entries(path)
    assert [e["seq"] for e in written] == list(range(len(written)))
    shape = [
        (e["type"], e.get("status"), e.get("tool_id"), e.get("name")) for e in written
    ]
    assert shape == [
        ("thinking", None, None, None),
        ("message", None, None, None),
        ("tool", "running", "t1", "read"),
        ("tool", "success", "t1", "read"),
        ("tool", "running", "t2", "mcp__ssebench__test_patch"),
        ("tool", "error", "t2", "mcp__ssebench__test_patch"),
        ("tool", "running", "t3", "bash"),
        # A tool still running when the session ends is closed.
        ("tool", "error", "t3", "bash"),
        ("complete", "success", None, None),
    ]
    assert written[1]["tokens"] == {"in": 100, "out": 5}
    assert written[2]["args"] == {"path": "a.c"}
    assert written[3]["result"] == "int main;"
    assert written[5]["error"] == "FAILED"
    complete = written[-1]
    assert complete["turns"] == 2
    assert complete["total_tokens"] == {"in": 100, "out": 5}


def test_only_the_last_response_decides_the_error(tmp_path: Path) -> None:
    dialog = PiDialog(tmp_path / "dialog.jsonl")
    dialog.handle(assistant([], stop="error", errorMessage="429 rate limited"))
    assert dialog.error == "429 rate limited"
    dialog.handle(assistant([{"type": "text", "text": "Done."}]))
    assert dialog.error is None
    dialog.handle(assistant([], stop="error"))
    assert dialog.error


def test_complete_is_written_once(tmp_path: Path) -> None:
    path = tmp_path / "dialog.jsonl"
    dialog = PiDialog(path)
    dialog.complete("timeout", "Stopped before the time limit")
    dialog.complete("error", "later")
    dialog.close()
    written = entries(path)
    assert [(e["type"], e["status"]) for e in written] == [("complete", "timeout")]
    assert written[0]["message"] == "Stopped before the time limit"


def test_an_unwritable_dialog_does_not_fail(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    _ = blocker.write_text("")
    dialog = PiDialog(blocker / "dialog.jsonl")
    dialog.handle(assistant([{"type": "text", "text": "hi"}]))
    dialog.complete("success")


CATALOG_ENTRY = {
    "id": "z-ai/glm-5.3-flash",
    "api": "openai-completions",
    "baseUrl": "https://openrouter.ai/api/v1",
    "provider": "openrouter",
    "reasoning": True,
    "cost": {"input": 0.12, "output": 0.38, "cacheRead": 0.02, "cacheWrite": 0},
    "contextWindow": 1048576,
    "maxTokens": 943718,
    "compat": {"thinkingFormat": "openrouter"},
}


def catalog(tmp_path: Path) -> Path:
    data = {
        "openai-completions": {"chat:z-ai/glm-5.3-flash": CATALOG_ENTRY},
        "anthropic-messages": {"chat:anthropic/claude-x": {"id": "anthropic/claude-x"}},
    }
    _ = (tmp_path / "openrouter.json").write_text(json.dumps(data))
    return tmp_path


def test_a_catalog_model_joins_its_provider_at_the_proxy(tmp_path: Path) -> None:
    found = catalog_entry("openrouter/z-ai/glm-5.3-flash", catalog(tmp_path))
    assert found == ("openrouter", CATALOG_ENTRY)

    provider, config = models_config(
        "glm-5.3-flash", "http://litellm:4000/", found, model_limits(None)
    )
    assert provider == "openrouter"
    entry = config["providers"]["openrouter"]
    assert entry["baseUrl"] == "http://litellm:4000/v1"
    assert entry["apiKey"] == "$SSE_API_KEY"
    (model,) = entry["models"]
    # The proxy knows the model by the run's name, and the catalog describes it.
    assert model["id"] == "glm-5.3-flash"
    assert model["compat"] == {"thinkingFormat": "openrouter"}
    assert model["maxTokens"] == 943718
    assert "baseUrl" not in model and "provider" not in model


def test_a_model_pi_does_not_know_gets_a_generic_entry(tmp_path: Path) -> None:
    root = catalog(tmp_path)
    for upstream in (
        "openrouter/vendor/unknown",
        "openrouter/anthropic/claude-x",  # not a Chat Completions entry
        "hosted_vllm/model",
        "openai/gpt-x",  # no catalog file
    ):
        assert catalog_entry(upstream, root) is None, upstream

    provider, config = models_config(
        "local-model", "http://litellm:4000", None, model_limits(None, root)
    )
    assert provider == "ssebench"
    (model,) = config["providers"]["ssebench"]["models"]
    assert model == {
        "id": "local-model",
        "name": "local-model",
        "api": "openai-completions",
        **GENERIC_PROFILE,
    }


@pytest.mark.parametrize(
    ("upstream", "info", "window", "answer"),
    [
        # LiteLLM's table and pi's catalog agree; the answer stays below the model's 128,000.
        ("anthropic/claude-x", (1000000, 128000), 1000000, 32768),
        # pi stops where a longer prompt costs more.
        ("openai/gpt-long", (922000, 128000), 272000, 32768),
        # pi's window includes the answer, and the provider's prompt limit is lower.
        ("openai/gpt-short", (272000, 128000), 272000, 32768),
        # Each source alone is enough.
        ("hosted_vllm/model", (64000, 8192), 64000, 8192),
        ("anthropic/claude-x", (None, None), 1000000, 32768),
        # Neither knows the model, or what the proxy says is no limit.
        ("hosted_vllm/model", (None, None), 128000, 32768),
        ("hosted_vllm/model", (0, "128000"), 128000, 32768),
    ],
)
def test_a_model_gets_its_real_limits(
    tmp_path: Path, upstream: str, info: tuple[Any, Any], window: int, answer: int
) -> None:
    def entry(model: str, context: int) -> dict[str, Any]:
        return {"id": model, "contextWindow": context, "maxTokens": 128000}

    claude = {"anthropic-messages": {"claude-x": entry("claude-x", 1000000)}}
    gpt = {
        "openai-responses": {
            "gpt-long": entry("gpt-long", 272000),
            "gpt-short": entry("gpt-short", 400000),
        }
    }
    _ = (tmp_path / "anthropic.json").write_text(json.dumps(claude))
    _ = (tmp_path / "openai.json").write_text(json.dumps(gpt))
    deployment = {
        "litellm_params": {"model": upstream},
        "model_info": {"max_input_tokens": info[0], "max_output_tokens": info[1]},
    }
    limits = model_limits(deployment, tmp_path)
    assert limits == {"contextWindow": window, "maxTokens": answer}

    _, config = models_config("m", "http://litellm:4000", None, limits)
    (model,) = config["providers"]["ssebench"]["models"]
    assert (model["contextWindow"], model["maxTokens"]) == (window, answer)


def test_a_cut_off_or_aborted_last_response_is_reported(tmp_path: Path) -> None:
    dialog = PiDialog(tmp_path / "dialog.jsonl")
    dialog.handle(assistant([{"type": "text", "text": "The fix is"}], stop="length"))
    assert dialog.error and "output token limit" in dialog.error
    dialog.handle(assistant([{"type": "text", "text": "Done."}]))
    assert dialog.error is None

    # The turn the limits extension aborts is no model call, and says why.
    aborted = assistant([], stop="aborted")
    dialog.handle(aborted)
    dialog.handle({"type": "turn_end", "message": aborted["message"]})
    dialog.handle(
        {
            "type": "entry_appended",
            "entry": {
                "type": "custom",
                "customType": "ssebench-limit",
                "data": {"reason": "Stopped at the limit of 100 model calls"},
            },
        }
    )
    assert dialog.turns == 0
    assert dialog.limit == "Stopped at the limit of 100 model calls"


def settings(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "agent-settings.json"
    _ = path.write_text(text)
    return path


def test_the_call_limit_is_read_from_the_agent_settings(tmp_path: Path) -> None:
    assert max_calls(tmp_path / "missing.json") is None
    assert max_calls(settings(tmp_path, "{}")) is None
    assert max_calls(settings(tmp_path, '{"PI_MAX_CALLS": "100"}')) == 100


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"PI_MAX_CALLS": "0"}',
        '{"PI_MAX_CALLS": "1_000"}',
        '{"PI_MAX_CALLS": "-1"}',
        '{"PI_MAX_CALLS": "9007199254740992"}',
        '{"PI_MAX_CALLS": 100}',
    ],
)
def test_a_call_limit_limits_ts_would_misread_is_refused(
    text: str, tmp_path: Path
) -> None:
    with pytest.raises(ValueError):
        _ = max_calls(settings(tmp_path, text))


def test_a_call_limit_reaches_limits_ts_and_turns_off_compaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pi_config

    monkeypatch.setattr(pi_config, "proxy_model", lambda *_: None)
    agent = tmp_path / "agent"
    _ = write_config(agent, "m", "http://litellm:4000", "k", "http://mcp", 60, 100)
    assert json.loads((agent / LIMITS_FILE).read_text()) == {"maxCalls": 100}
    pi_settings = json.loads((agent / "settings.json").read_text())
    assert pi_settings["compaction"] == {"enabled": False}
    assert pi_settings["cacheWarming"] == "off"

    _ = write_config(agent, "m", "http://litellm:4000", "k", "http://mcp", 60, None)
    assert not (agent / LIMITS_FILE).exists()
    assert "compaction" not in json.loads((agent / "settings.json").read_text())


@pytest.mark.parametrize("calls", [None, 100])
def test_pi_outlasts_a_provider_or_proxy_that_is_down_for_a_minute(
    tmp_path: Path, calls: int | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pi_config

    monkeypatch.setattr(pi_config, "proxy_model", lambda *_: None)
    _ = write_config(tmp_path, "m", "http://litellm:4000", "k", "http://mcp", 60, calls)
    retry = json.loads((tmp_path / "settings.json").read_text())["retry"]

    # pi doubles the pause from 2 seconds up to a minute.
    assert sum(min(2 * 2**n, 60) for n in range(retry["maxRetries"])) > 60
    # limits.ts does not see the provider's own retries.
    assert retry.get("provider") == ({"maxRetries": 0} if calls else None)


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
def test_a_full_disk_does_not_stop_pi(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # sse.project reads the task from the daemon when it is imported.
    monkeypatch.setitem(sys.modules, "sse.project", ModuleType("sse.project"))
    spec = importlib.util.spec_from_file_location(
        "pi_sse_main", Path(__file__).parents[1] / "main.py"
    )
    assert spec and spec.loader
    wrapper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wrapper)
    monkeypatch.setattr(wrapper, "project", SimpleNamespace(source=tmp_path))
    pi = tmp_path / "pi"
    _ = pi.write_text(
        "#!/bin/sh\ncat >/dev/null\n"
        "i=0; while [ $i -lt 4000 ]; do i=$((i+1)); "
        'echo "{\\"type\\": \\"noise\\", \\"text\\": \\"0123456789012345678901234567890123456789\\"}"; done\n'
        f"touch {tmp_path}/finished\n"
    )
    pi.chmod(0o755)
    monkeypatch.setattr(wrapper, "PI", pi)
    for name in ("pi-events.jsonl", "dialog.jsonl"):
        (tmp_path / name).symlink_to("/dev/full")

    dialog = PiDialog(tmp_path / "dialog.jsonl")
    with open("/dev/full", "w") as full:
        monkeypatch.setattr(sys, "stderr", full)
        status = asyncio.run(
            wrapper.run_pi(dialog, "Fix.", "p", "m", tmp_path, 20, False)
        )
        dialog.close()
        monkeypatch.undo()
        with suppress(OSError):
            full.close()

    assert (tmp_path / "finished").exists() and status == 0
