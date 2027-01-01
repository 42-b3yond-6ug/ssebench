"""The LiteLLM configuration that images/litellm/config_gen.py bakes into the proxy image."""

import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_model_info_prices_win_over_the_cost_a_provider_returns():
    script = ROOT / "images" / "litellm" / "config_gen.py"
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, check=True).stdout
    settings = yaml.safe_load(out)["litellm_settings"]
    assert settings["custom_pricing_overrides_provider_returned_cost"] is True
