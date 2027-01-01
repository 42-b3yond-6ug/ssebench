"""The LiteLLM configuration that images/litellm/config_gen.py bakes into the proxy image."""

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def config():
    script = ROOT / "images" / "litellm" / "config_gen.py"
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True).stdout
    return yaml.safe_load(out)


def test_model_info_prices_win_over_the_cost_a_provider_returns():
    assert config()["litellm_settings"]["custom_pricing_overrides_provider_returned_cost"] is True


def test_the_proxy_marks_claude_prompts_for_caching():
    assert config()["litellm_settings"]["enable_anthropic_prompt_caching"] is True


def test_the_proxy_books_spend_within_seconds():
    assert config()["general_settings"]["proxy_batch_write_at"] == 1
