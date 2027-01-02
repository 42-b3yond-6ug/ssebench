#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(dirname "$(realpath "${BASH_SOURCE[0]}")")"
cd "$SCRIPT_DIR" || exit 1

# The run container reaches the LiteLLM proxy only: turn off pi's start-up
# network operations and version check.
export PI_OFFLINE=1
export PI_SKIP_VERSION_CHECK=1

echo "[run.sh] Launching pi agent..."
# A Python task's image has a `python` with the project's dependencies. `uv run` would put the wrapper's own
# before it, for the agent too. On the other images the agent keeps the wrapper's, often the only one there.
if command -v python >/dev/null; then
  exec ../../../.venv/bin/python main.py
fi
# The image holds the environment, and the run container has no internet.
exec uv run --offline --no-sync main.py
