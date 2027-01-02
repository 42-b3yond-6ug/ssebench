"""pi's configuration for one run: the model behind the proxy, settings and MCP."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import httpx

PI_HOME = Path("/opt/pi")
CATALOG = PI_HOME / "lib/node_modules/@earendil-works/pi-ai/dist/providers/data"

# LiteLLM's provider prefix -> pi's provider ID, for the providers of models/.
PI_PROVIDERS = {
    "openrouter": "openrouter",
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google",
    "xai": "xai",
}

# The fields of a catalog entry that describe the model rather than where it is.
PROFILE_FIELDS = (
    "reasoning",
    "thinkingLevelMap",
    "input",
    "inputLimits",
    "cost",
    "contextWindow",
    "maxTokens",
    "compat",
)

# For a model pi's catalog does not know: the proxy speaks the OpenAI API and
# maps `reasoning_effort` to each provider's own parameter.
GENERIC_PROFILE: dict[str, Any] = {
    "reasoning": True,
    "input": ["text"],
    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
    "contextWindow": 128000,
    "maxTokens": 32768,
    "compat": {"thinkingFormat": "openai"},
}

# The longest answer pi asks for, close to the 32,000 tokens of Claude Code. The
# models allow more, often 128,000, but the proxy holds the price of the longest
# answer against the run's budget during a call, and refuses the next call when
# its price does not fit beside a hold that is still open.
MAX_ANSWER: int = GENERIC_PROFILE["maxTokens"]

# The agent's settings, which the entrypoint writes from `--agent-setting`.
AGENT_SETTINGS = Path("/run/ssebench-agent/agent-settings.json")
# JavaScript's Number.MAX_SAFE_INTEGER: limits.ts reads the limit as a double.
MAX_SAFE_INTEGER = 2**53 - 1
# limits.ts reads the call limit from here, in pi's configuration directory.
LIMITS_FILE = "ssebench-limits.json"

# pi's default of 3 retries gives up within a minute of an overloaded provider or
# a restarting proxy, which the other agents outlast. The pause doubles from 2
# seconds up to a minute. pi never retries when the account has no credit left.
RETRY: dict[str, Any] = {"maxRetries": 6}
SETTINGS: dict[str, Any] = {"enableAnalytics": False, "retry": RETRY}
# With a call limit, every model request must pass limits.ts, which sees only
# the agent loop's requests. Compaction and cache warming call the model
# outside it, and provider-level retries resend without it.
LIMITED_SETTINGS: dict[str, Any] = {
    "compaction": {"enabled": False},
    "cacheWarming": "off",
    "retry": RETRY | {"provider": {"maxRetries": 0}},
}


def _log(message: str) -> None:
    print(f"[pi] {message}", file=sys.stderr, flush=True)


def proxy_model(base_url: str, api_key: str, model: str) -> dict[str, Any] | None:
    """The proxy's deployment of `model`: its `litellm_params` and `model_info`.

    The run's key may read the information of its own model only.
    """
    try:
        response = httpx.get(
            f"{base_url.rstrip('/')}/v1/model/info",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=30,
        )
        response.raise_for_status()
        entries = response.json().get("data") or []
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        reason = str(e).splitlines()[0] if str(e) else type(e).__name__
        _log(f"cannot read the model information from the proxy: {reason}")
        return None
    for entry in entries:
        if isinstance(entry, dict) and entry.get("model_name") == model:
            return entry
    return None


def upstream_model(deployment: dict[str, Any] | None) -> str | None:
    """The LiteLLM model of a deployment, such as `openrouter/z-ai/glm-5.3-flash`."""
    upstream = ((deployment or {}).get("litellm_params") or {}).get("model")
    return upstream if isinstance(upstream, str) else None


def catalog_entries(
    upstream: str, catalog: Path = CATALOG
) -> tuple[str, dict[str, dict[str, Any]]] | None:
    """pi's provider ID and its catalog entries for a LiteLLM model, by API."""
    prefix, _, model_id = upstream.partition("/")
    provider = PI_PROVIDERS.get(prefix)
    if provider is None or not model_id:
        return None
    try:
        data = json.loads((catalog / f"{provider}.json").read_text())
    except (OSError, ValueError):
        return None
    found = {
        api: entry
        for api, entries in (data if isinstance(data, dict) else {}).items()
        if isinstance(entries, dict)
        for entry in entries.values()
        if isinstance(entry, dict) and entry.get("id") == model_id
    }
    return (provider, found) if found else None


def catalog_entry(
    upstream: str, catalog: Path = CATALOG
) -> tuple[str, dict[str, Any]] | None:
    """pi's provider ID and catalog entry for a LiteLLM model, if pi knows it.

    Only Chat Completions entries qualify: that is the API the proxy serves for
    every model, and the one the entry's compatibility settings describe.
    """
    provider, entries = catalog_entries(upstream, catalog) or ("", {})
    entry = entries.get("openai-completions")
    return (provider, entry) if entry else None


def model_limits(
    deployment: dict[str, Any] | None, catalog: Path = CATALOG
) -> dict[str, int]:
    """`contextWindow` and `maxTokens` for a model without a catalog entry of its own.

    The window is the smaller one of LiteLLM's model table, which the proxy
    reports, and pi's catalog. They differ for OpenAI's models only: pi's catalog
    stops at 272,000 tokens where a longer prompt costs twice as much per token,
    and counts the answer in for models whose prompt may have 272,000 tokens.
    What neither knows keeps the generic value.
    """
    info = (deployment or {}).get("model_info") or {}
    _, entries = catalog_entries(upstream_model(deployment) or "", catalog) or ("", {})

    def smallest(*values: object) -> int | None:
        known = [v for v in values if type(v) is int and v > 0]
        return min(known, default=None)

    window = smallest(
        info.get("max_input_tokens"),
        *(entry.get("contextWindow") for entry in entries.values()),
    )
    answer = smallest(
        MAX_ANSWER,
        info.get("max_output_tokens"),
        *(entry.get("maxTokens") for entry in entries.values()),
    )
    return {
        "contextWindow": window or GENERIC_PROFILE["contextWindow"],
        "maxTokens": answer or MAX_ANSWER,
    }


def models_config(
    model: str,
    base_url: str,
    found: tuple[str, dict[str, Any]] | None,
    limits: dict[str, int],
) -> tuple[str, dict[str, Any]]:
    """pi's provider for the run and the `models.json` that defines it.

    A model in pi's catalog joins the catalog's provider, with the proxy as its
    base URL, so pi treats it as it treats that provider's own models. Any other
    model gets the generic profile with `limits`.
    """
    if found is None:
        provider, profile = "ssebench", GENERIC_PROFILE | limits
    else:
        provider, entry = found
        profile = {k: entry[k] for k in PROFILE_FIELDS if k in entry}
    config = {
        "providers": {
            provider: {
                "baseUrl": f"{base_url.rstrip('/')}/v1",
                "api": "openai-completions",
                # pi reads the key from the environment, so it is not in the file.
                "apiKey": "$SSE_API_KEY",
                "models": [
                    {
                        "id": model,
                        "name": model,
                        "api": "openai-completions",
                        **profile,
                    }
                ],
            }
        }
    }
    return provider, config


def mcp_config(mcp_url: str, timeout: int) -> dict[str, Any]:
    """The MCP server's `test_patch` as a tool pi declares to the model."""
    return {
        "mcpServers": {
            "ssebench": {
                "url": mcp_url,
                "exposure": "direct",
                # A test_patch call builds and tests the project.
                "timeout": timeout,
                "description": "Builds and tests the current source tree",
            }
        }
    }


def max_calls(settings_file: Path = AGENT_SETTINGS) -> int | None:
    """The call limit, PI_MAX_CALLS, from the agent's settings; None when not set.

    `ssebench run --agent-setting` checks it against agent.yaml; it is checked
    again here, since limits.ts would read anything else as no limit.

    Raises:
        ValueError: The settings are not JSON, or the limit is not a whole number from 1.
    """
    try:
        values = json.loads(settings_file.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ValueError(
            f"cannot read the agent's settings in {settings_file}: {e}"
        ) from None
    value = values.get("PI_MAX_CALLS") if isinstance(values, dict) else None
    if value is None:
        return None
    if not (
        isinstance(value, str)
        and value.isdecimal()
        and 0 < int(value) <= MAX_SAFE_INTEGER
    ):
        raise ValueError(f"PI_MAX_CALLS must be a whole number from 1, not {value!r}")
    return int(value)


def write_config(
    agent_dir: Path,
    model: str,
    base_url: str,
    api_key: str,
    mcp_url: str,
    timeout: int,
    calls: int | None,
) -> str:
    """Write pi's configuration into `agent_dir`, with the call limit for limits.ts.

    Returns pi's provider for the model.
    """
    deployment = proxy_model(base_url, api_key, model)
    upstream = upstream_model(deployment)
    found = catalog_entry(upstream) if upstream else None
    if found:
        _log(f"model {model}: pi's catalog entry {found[0]}/{found[1]['id']}")
    else:
        _log(
            f"model {model} ({upstream or 'unknown upstream'}): no Chat Completions model in pi's catalog"
        )
    provider, models = models_config(model, base_url, found, model_limits(deployment))
    (entry,) = models["providers"][provider]["models"]
    _log(
        f"limits: context {entry.get('contextWindow')} tokens, answer {entry.get('maxTokens')} tokens"
    )
    agent_dir.mkdir(parents=True, exist_ok=True)
    files: dict[str, Any] = {
        "models.json": models,
        "settings.json": SETTINGS | (LIMITED_SETTINGS if calls else {}),
        "mcp.json": mcp_config(mcp_url, timeout),
    }
    if calls:
        files[LIMITS_FILE] = {"maxCalls": calls}
    else:
        (agent_dir / LIMITS_FILE).unlink(missing_ok=True)
    for name, content in files.items():
        _ = (agent_dir / name).write_text(json.dumps(content, indent=2) + "\n")
    return provider
