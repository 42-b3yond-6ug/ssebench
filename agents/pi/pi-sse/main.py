"""Runs the pi coding agent on the task, through the run's LiteLLM proxy.

pi runs in JSON mode with its default tools (read, bash, edit, write) and the
MCP server's `test_patch`. The wrapper records the session in the archive:

- dialog.jsonl, in the dialog protocol, for the web UI;
- pi-events.jsonl, pi's event stream without its streaming deltas;
- pi-sessions/, pi's own session file.

It stops pi shortly before the time limit. PI_MAX_CALLS and PI_MAX_COST_USD,
when set, also limit the model calls and their cost (at the proxy's prices);
limits.ts enforces them inside pi. govuln-gym ran pi with 100 calls and 1 USD.

Exit status: 0 when pi finished, 1 when the model's last response was an error
or cut off, or when the wrapper cannot start pi, EXIT_LIMIT at a call or cost
limit, 124 at the time limit, otherwise pi's own.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import BinaryIO

from sse import project
from sse.prompt import task_prompt

from pi_config import PI_HOME, limits, write_config
from pi_dialog import PiDialog

PI = PI_HOME / "bin/pi"
MCP_URL = "http://localhost:3000/mcp"
LIMITS_EXTENSION = Path(__file__).with_name("limits.ts")
LIMIT_NAMES = ("PI_MAX_CALLS", "PI_MAX_COST_USD")
EXIT_LIMIT = 3
EXIT_TIMEOUT = 124
# pi's events hold whole conversations (agent_end), far beyond asyncio's 64 KiB.
LINE_LIMIT = 1 << 30
STOP_GRACE = 10


def log(message: str) -> None:
    print(f"[pi] {message}", file=sys.stderr, flush=True)


def stdin_prompt(prompt: str) -> tuple[str, list[str]]:
    """(standard input, trailing argv messages) that pi joins back into `prompt`.

    pi trims the prompt it reads from standard input and appends the first argv
    message verbatim, so the trailing whitespace goes on argv. The prompt is not
    on argv itself: an agent that stops a process with `pkill -f <word>` would
    match pi's command line whenever the word is in the prompt.
    """
    body = prompt.rstrip()
    tail = prompt[len(body) :]
    return body, [tail] if tail else []


async def stop(process: asyncio.subprocess.Process) -> None:
    """Stop pi and the commands it started (its process group)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            return
        try:
            _ = await asyncio.wait_for(process.wait(), STOP_GRACE)
            return
        except TimeoutError:
            continue


async def run_pi(
    dialog: PiDialog,
    prompt: str,
    provider: str,
    model: str,
    archive: Path,
    seconds: float,
    limits: dict[str, str],
) -> int:
    body, tail = stdin_prompt(prompt)
    extensions = ["--extension", str(LIMITS_EXTENSION)] if limits else []
    argv = [
        str(PI),
        "--mode",
        "json",
        "--provider",
        provider,
        "--model",
        model,
        "--session-dir",
        str(archive / "pi-sessions"),
        # The same blank configuration in every run: nothing from the project.
        "--no-context-files",
        "--no-skills",
        "--no-prompt-templates",
        "--no-themes",
        "--no-approve",
        "--offline",
        *extensions,
        "--",
        *tail,
    ]
    process = await asyncio.create_subprocess_exec(
        *argv,
        cwd=project.source,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=LINE_LIMIT,
        start_new_session=True,
        # pi gets the limits in the canonical form limits.ts reads.
        env={**{k: v for k, v in os.environ.items() if k not in LIMIT_NAMES}, **limits},
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(body.encode())
    await process.stdin.drain()
    process.stdin.close()
    stdout = process.stdout

    async def read(events: BinaryIO) -> None:
        while line := await stdout.readline():
            # message_end repeats what the streaming deltas say.
            if not line.startswith(b'{"type":"message_update"'):
                _ = events.write(line)
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                dialog.handle(event)

    timed_out = False
    with (archive / "pi-events.jsonl").open("wb") as events:
        try:
            await asyncio.wait_for(read(events), seconds)
        except TimeoutError:
            timed_out = True
    if timed_out:
        log("stopping pi before the time limit")
        await stop(process)
    code = await process.wait()
    if code < 0:
        code = 128 - code
    log(f"pi exited with status {code}")

    if timed_out:
        dialog.complete("timeout", "Stopped before the time limit")
        return EXIT_TIMEOUT
    if dialog.limit:
        log(dialog.limit)
        dialog.complete("error", dialog.limit)
        return EXIT_LIMIT
    if code != 0:
        dialog.complete("error", f"pi exited with status {code}")
        return code
    if dialog.error:
        dialog.complete("error", dialog.error)
        return 1
    dialog.complete("success")
    return 0


async def main() -> int:
    started = time.monotonic()
    try:
        model = os.environ["SSE_MODEL_NAME"]
        base_url = os.environ["SSE_BASE_URL"]
        api_key = os.environ["SSE_API_KEY"]
    except KeyError as e:
        log(f"missing environment variable {e}")
        return 1
    timeout = int(os.environ.get("TIMEOUT", "3600"))
    archive = Path(os.environ.get("SSE_ARCHIVE", "/tmp/sse-archive"))
    try:
        run_limits = limits(os.environ)
    except ValueError as e:
        log(str(e))
        return 1

    # pi's default configuration directory.
    agent_dir = Path.home() / ".pi" / "agent"
    provider, uncounted = write_config(
        agent_dir, model, base_url, api_key, MCP_URL, timeout, bool(run_limits)
    )
    if "PI_MAX_COST_USD" in run_limits and uncounted:
        log(
            f"PI_MAX_COST_USD is set, but pi cannot count the cost of {model}: "
            f"{uncounted}. Run it without a cost limit; the proxy's budget still applies"
        )
        return 1
    if run_limits:
        shown = ", ".join(f"{k}={v}" for k, v in run_limits.items())
        log(f"limits: {shown}; compaction and cache warming are off")

    dialog = PiDialog(archive / "dialog.jsonl")
    dialog.write(
        "init",
        data={
            "task": project.metadata.id,
            "cwd": str(project.source),
            "model": model,
            "agent": "pi",
        },
    )
    prompt = task_prompt()
    dialog.write("prompt", content=prompt)
    # The entrypoint kills the agent at the time limit; stop pi first, so that
    # the dialog and the session end properly.
    margin = min(30, timeout // 10)
    seconds = max(1.0, timeout - margin - (time.monotonic() - started))
    try:
        return await run_pi(
            dialog, prompt, provider, model, archive, seconds, run_limits
        )
    except Exception as e:
        dialog.complete("error", str(e))
        raise
    finally:
        dialog.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
