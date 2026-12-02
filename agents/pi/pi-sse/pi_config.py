"""pi's configuration for one run: the model behind the proxy, settings and MCP."""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Mapping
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

INTEGER = re.compile(r"[0-9]+")
NUMBER = re.compile(r"([0-9]+(\.[0-9]*)?|\.[0-9]+)([eE][+-]?[0-9]+)?")
MAX_SAFE_INTEGER = 2**53 - 1

SETTINGS: dict[str, Any] = {"enableInstallTelemetry": False, "enableAnalytics": False}
# With a call or cost limit, every model request must pass limits.ts, which sees
# only the agent loop's requests. Compaction and cache warming call the model
# outside it, and provider-level retries resend without it.
LIMITED_SETTINGS: dict[str, Any] = {
    "compaction": {"enabled": False},
    "cacheWarming": "off",
    "retry": {"provider": {"maxRetries": 0}},
}

# LiteLLM's price fields (USD per token) -> pi's (USD per million tokens).
PRICE_FIELDS = {
    "input": "input_cost_per_token",
    "output": "output_cost_per_token",
    "cacheRead": "cache_read_input_token_cost",
    "cacheWrite": "cache_creation_input_token_cost",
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


def _price(info: dict[str, Any], field: str) -> float | None:
    value = info.get(PRICE_FIELDS[field])
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) * 1e6 if math.isfinite(value) and value >= 0 else None


def proxy_prices(deployment: dict[str, Any] | None) -> dict[str, float] | None:
    """The prices the proxy charges for a deployment, in pi's units; None when unpriced.

    A missing cache rate is the input rate, as the proxy charges it; an explicit
    zero stays zero.
    """
    info = (deployment or {}).get("model_info") or {}
    input_price, output_price = _price(info, "input"), _price(info, "output")
    if not input_price or not output_price:
        return None
    prices = {"input": input_price, "output": output_price}
    for field in ("cacheRead", "cacheWrite"):
        price = _price(info, field)
        prices[field] = input_price if price is None else price
    return prices


def tiered_prices(deployment: dict[str, Any] | None) -> list[str]:
    """The proxy's price fields for a deployment that pi's flat rates cannot represent.

    Such as Gemini's rates above 200k input tokens, which LiteLLM names
    `input_cost_per_token_above_200k_tokens`.
    """
    info = (deployment or {}).get("model_info") or {}
    return sorted(
        name
        for name, value in info.items()
        if ("_above_" in name or "tier" in name) and value not in (None, [], {})
    )


def catalog_entry(
    upstream: str, catalog: Path = CATALOG
) -> tuple[str, dict[str, Any]] | None:
    """pi's provider ID and catalog entry for a LiteLLM model, if pi knows it.

    Only Chat Completions entries qualify: that is the API the proxy serves for
    every model, and the one the entry's compatibility settings describe.
    """
    prefix, _, model_id = upstream.partition("/")
    provider = PI_PROVIDERS.get(prefix)
    if provider is None or not model_id:
        return None
    try:
        data = json.loads((catalog / f"{provider}.json").read_text())
    except (OSError, ValueError):
        return None
    entries = data.get("openai-completions") if isinstance(data, dict) else None
    for entry in (entries or {}).values():
        if isinstance(entry, dict) and entry.get("id") == model_id:
            return provider, entry
    return None


def models_config(
    model: str,
    base_url: str,
    found: tuple[str, dict[str, Any]] | None,
    prices: dict[str, float] | None = None,
) -> tuple[str, dict[str, Any]]:
    """pi's provider for the run and the `models.json` that defines it.

    A model in pi's catalog joins the catalog's provider, with the proxy as its
    base URL, so pi treats it as it treats that provider's own models. The
    proxy's `prices` replace the catalog's, so that pi counts the cost the run
    is charged.
    """
    if found is None:
        provider, profile = "ssebench", dict(GENERIC_PROFILE)
    else:
        provider, entry = found
        profile = {k: entry[k] for k in PROFILE_FIELDS if k in entry}
    if prices is not None:
        profile["cost"] = prices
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


def limits(env: Mapping[str, str]) -> dict[str, str]:
    """The call and cost limits that are set, in the canonical form limits.ts reads.

    `ssebench run --agent-setting` checks them against agent.yaml; they are
    checked again here, where a value JavaScript reads differently (`1_000` is
    NaN there) would switch a limit off.

    Raises:
        ValueError: A limit is not a positive number that JavaScript reads exactly.
    """
    found: dict[str, str] = {}
    calls = env.get("PI_MAX_CALLS")
    if calls is not None:
        if not INTEGER.fullmatch(calls) or not 0 < int(calls) <= MAX_SAFE_INTEGER:
            raise ValueError(
                f"PI_MAX_CALLS must be a whole number from 1, not {calls!r}"
            )
        found["PI_MAX_CALLS"] = str(int(calls))
    cost = env.get("PI_MAX_COST_USD")
    if cost is not None:
        if not NUMBER.fullmatch(cost) or not 0 < float(cost) < math.inf:
            raise ValueError(f"PI_MAX_COST_USD must be a positive number, not {cost!r}")
        found["PI_MAX_COST_USD"] = repr(float(cost))
    return found


def write_config(
    agent_dir: Path,
    model: str,
    base_url: str,
    api_key: str,
    mcp_url: str,
    timeout: int,
    limited: bool,
) -> tuple[str, str | None]:
    """Write pi's configuration into `agent_dir`.

    Returns pi's provider for the model, and why pi cannot count its cost (no
    prices from the proxy, or prices pi's flat rates cannot represent), or None.
    """
    deployment = proxy_model(base_url, api_key, model)
    upstream = upstream_model(deployment)
    found = catalog_entry(upstream) if upstream else None
    if found:
        _log(f"model {model}: pi's catalog entry {found[0]}/{found[1]['id']}")
    else:
        _log(f"model {model} ({upstream or 'unknown upstream'}): not in pi's catalog")
    prices = proxy_prices(deployment)
    provider, models = models_config(model, base_url, found, prices)
    agent_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "models.json": models,
        "settings.json": SETTINGS | (LIMITED_SETTINGS if limited else {}),
        "mcp.json": mcp_config(mcp_url, timeout),
    }
    for name, content in files.items():
        _ = (agent_dir / name).write_text(json.dumps(content, indent=2) + "\n")
    tiers = tiered_prices(deployment)
    if prices is None:
        uncounted = "the proxy has no prices for it"
    elif tiers:
        uncounted = f"the proxy prices it in tiers ({', '.join(tiers)}), and pi counts flat rates"
    else:
        uncounted = None
    return provider, uncounted
