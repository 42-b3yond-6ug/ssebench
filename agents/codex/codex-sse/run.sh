#!/bin/bash
set -euo pipefail

# change cwd to current folder
SCRIPT_PATH="$(realpath "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(dirname "$SCRIPT_PATH")"
cd "$SCRIPT_DIR" || exit 1

# Launch the agent
echo "[run.sh] Launching Codex agent..."
# A Python task's image has a `python` with the project's dependencies. `uv run` would put the wrapper's own
# before it, for the agent too. On the other images the agent keeps the wrapper's, often the only one there.
if command -v python >/dev/null; then
  exec ../../../.venv/bin/python main.py
fi
# The image holds the environment, and the run container has no internet.
exec uv run --offline --no-sync main.py
