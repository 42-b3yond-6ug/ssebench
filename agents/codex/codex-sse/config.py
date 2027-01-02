# Check https://github.com/openai/codex/blob/main/docs/example-config.md
# for the full config template
CONFIG_TEMPLATE = {
    "model": "",
    "review_model": "",
    "model_provider": "ssebench",
    "approval_policy": "never",
    "sandbox_mode": "workspace-write",
    # A run measures what the agent does with the repository.
    "web_search": "disabled",
    # The run container reaches the LiteLLM proxy only.
    "check_for_update_on_startup": False,
    "analytics": {"enabled": False},
    "otel": {"metrics_exporter": "none"},
    # Plugin support syncs a plugin catalogue from GitHub and ChatGPT at start-up.
    "features": {"plugins": False},
    "mcp_servers": {
        "ssebench": {
            "url": "",
            "startup_timeout_sec": 300.0,
            "tool_timeout_sec": 3600.0,
        }
    },
    "model_providers": {
        "ssebench": {
            "name": "SSE-Bench",
            "base_url": "",
            "wire_api": "responses",
            "env_key": "SSE_API_KEY",
            # How often Codex asks again for an answer that broke off. The pause doubles
            # from 0.2 seconds, so its default of 5 gives up within ten seconds of a
            # provider or network that the other agents outlast for a minute.
            "stream_max_retries": 9,
        }
    },
}
