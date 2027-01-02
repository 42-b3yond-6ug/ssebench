"""OpenCode agent factory for the oracle plugin.

The agent uses the run's model through LiteLLM, taken from the SSE_* environment
variables. build_opencode_config raises ValueError if they are not set, so call
this only after checking them.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from sse.ai import OpenCodeAgent, build_opencode_config

logger = logging.getLogger(__name__)

REVIEWER = "sse-runner"
"""The user the review runs as: the one that runs the agent's code in every check, and can reach neither the
results nor the admin socket."""


@asynccontextmanager
async def make_opencode_agent() -> AsyncIterator[OpenCodeAgent]:
    """An OpenCode agent in a copy of the graded project, using the run's model.

    The plugin runs as root, next to the grade. The model reads what the agent wrote and may do as it says, so
    nothing it runs may run as root.
    """
    logger.info("Using the run's built-in model through LiteLLM")
    graded = os.environ.get("SSE_REPO_PATH", "/ssebench-repo")
    # What the model started may still write to the copy when the review has ended.
    with tempfile.TemporaryDirectory(prefix="oracle-", ignore_cleanup_errors=True) as scratch:
        # Under a name that says what it is, since the prompt gives it.
        copy = Path(scratch) / "project"
        # Not shutil.copytree, which the agent can stop with a deep enough directory in its patch.
        _ = subprocess.run(["cp", "-RP", graded, str(copy)], check=True)
        shutil.rmtree(copy / ".git", ignore_errors=True)
        _ = subprocess.run(["chown", "-hR", f"{REVIEWER}:", scratch], check=True)
        async with OpenCodeAgent(str(copy), config=build_opencode_config(), user=REVIEWER) as agent:
            yield agent
