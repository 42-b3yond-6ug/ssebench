"""The pi wrapper's conversion of pi's events and its model configuration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pi_config import (
    GENERIC_PROFILE,
    catalog_entry,
    limits,
    models_config,
    proxy_prices,
    tiered_prices,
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
    assert dialog.cost == 0.25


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

    provider, config = models_config("glm-5.3-flash", "http://litellm:4000/", found)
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

    provider, config = models_config("local-model", "http://litellm:4000", None)
    assert provider == "ssebench"
    (model,) = config["providers"]["ssebench"]["models"]
    assert model == {
        "id": "local-model",
        "name": "local-model",
        "api": "openai-completions",
        **GENERIC_PROFILE,
    }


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


DEPLOYMENT = {
    "model_name": "glm-5.3-flash",
    "litellm_params": {"model": "openrouter/z-ai/glm-5.3-flash"},
    "model_info": {
        "input_cost_per_token": 1.5e-07,
        "output_cost_per_token": 5.0e-07,
        "cache_read_input_token_cost": 3.0e-08,
        "cache_creation_input_token_cost": 0,
    },
}


def with_info(**info: Any) -> dict[str, Any]:
    return {**DEPLOYMENT, "model_info": info}


def test_the_proxy_prices_replace_the_catalog_prices(tmp_path: Path) -> None:
    prices = proxy_prices(DEPLOYMENT)
    # An explicit zero cache rate stays zero.
    assert prices == pytest.approx(
        {"input": 0.15, "output": 0.5, "cacheRead": 0.03, "cacheWrite": 0.0}
    )
    found = catalog_entry("openrouter/z-ai/glm-5.3-flash", catalog(tmp_path))
    for chosen in (found, None):
        _, config = models_config(
            "glm-5.3-flash", "http://litellm:4000", chosen, prices
        )
        (provider,) = config["providers"].values()
        assert provider["models"][0]["cost"] == prices


def test_missing_cache_rates_cost_the_input_rate() -> None:
    prices = proxy_prices(
        with_info(input_cost_per_token=1e-06, output_cost_per_token=2e-06)
    )
    assert prices == pytest.approx(
        {"input": 1.0, "output": 2.0, "cacheRead": 1.0, "cacheWrite": 1.0}
    )


@pytest.mark.parametrize(
    "info",
    [
        {},
        {"input_cost_per_token": None, "output_cost_per_token": 5e-07},
        {"input_cost_per_token": 1e-07, "output_cost_per_token": 0},
        {"input_cost_per_token": float("inf"), "output_cost_per_token": 5e-07},
        {"input_cost_per_token": True, "output_cost_per_token": 5e-07},
    ],
)
def test_a_model_without_usable_proxy_prices_is_unpriced(info: dict[str, Any]) -> None:
    assert proxy_prices(with_info(**info)) is None


def test_limits_are_off_unless_set_and_canonical() -> None:
    assert limits({}) == {}
    assert limits({"PI_MAX_CALLS": "0100", "PI_MAX_COST_USD": "1"}) == {
        "PI_MAX_CALLS": "100",
        "PI_MAX_COST_USD": "1.0",
    }


@pytest.mark.parametrize(
    "env",
    [
        {"PI_MAX_CALLS": "1_000"},
        {"PI_MAX_CALLS": "0"},
        {"PI_MAX_CALLS": "-1"},
        {"PI_MAX_CALLS": "9007199254740992"},
        {"PI_MAX_COST_USD": "1e999"},
        {"PI_MAX_COST_USD": "nan"},
        {"PI_MAX_COST_USD": "0"},
        {"PI_MAX_COST_USD": "1_0"},
    ],
)
def test_a_limit_javascript_would_misread_is_refused(env: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        _ = limits(env)


def test_tiered_prices_are_found() -> None:
    gemini = with_info(
        input_cost_per_token=2e-06,
        output_cost_per_token=1.2e-05,
        input_cost_per_token_above_200k_tokens=4e-06,
        output_cost_per_token_above_200k_tokens=1.8e-05,
        input_cost_per_token_above_128k_tokens=None,
        tiered_pricing=[],
    )
    assert tiered_prices(gemini) == [
        "input_cost_per_token_above_200k_tokens",
        "output_cost_per_token_above_200k_tokens",
    ]
    assert tiered_prices(DEPLOYMENT) == []


def test_a_cost_limit_needs_flat_proxy_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pi_config

    def configure(info: dict[str, Any]) -> str | None:
        monkeypatch.setattr(pi_config, "proxy_model", lambda *_: with_info(**info))
        _, uncounted = pi_config.write_config(
            tmp_path / "agent", "m", "http://litellm:4000", "k", "http://mcp", 60, True
        )
        return uncounted

    flat = {"input_cost_per_token": 1e-06, "output_cost_per_token": 2e-06}
    assert configure(flat) is None
    tiered = configure(flat | {"input_cost_per_token_above_200k_tokens": 2e-06})
    assert tiered and "input_cost_per_token_above_200k_tokens" in tiered
    assert configure({}) == "the proxy has no prices for it"
    settings = json.loads((tmp_path / "agent" / "settings.json").read_text())
    assert settings["compaction"] == {"enabled": False}
