#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
cd "$SCRIPT_DIR" || exit 1

# The run container reaches the LiteLLM proxy only: turn off pi's start-up
# network operations and version check.
export PI_OFFLINE=1
export PI_SKIP_VERSION_CHECK=1

echo "[run.sh] Launching pi agent..."
# The image holds the environment, and the run container has no internet.
exec uv run --offline --no-sync main.py
