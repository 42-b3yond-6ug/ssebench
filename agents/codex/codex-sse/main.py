import asyncio
import json
import os
import sys
from asyncio.streams import StreamReader
from pathlib import Path

import toml
from sse import project
from sse.prompt import task_prompt

from config import CONFIG_TEMPLATE
from dialog import DialogWriter, say


def generate_config(api_key: str, base_url: str, model: str, mcp_url: str):
    global CONFIG_TEMPLATE
    CONFIG_TEMPLATE["model"] = model
    CONFIG_TEMPLATE["review_model"] = model
    CONFIG_TEMPLATE["model_providers"]["ssebench"]["base_url"] = base_url
    CONFIG_TEMPLATE["mcp_servers"]["ssebench"]["url"] = mcp_url

    codex_config_folder = Path.home() / ".codex"
    codex_config_folder.mkdir(parents=True, exist_ok=True)
    with open(codex_config_folder / "config.toml", "w") as f:
        toml.dump(CONFIG_TEMPLATE, f)


def record_dialog(dialog: DialogWriter, line: str):
    """Feed one stdout line of `codex exec --json` to the dialog; never raises."""
    try:
        event = json.loads(line)
        if isinstance(event, dict):
            dialog.process_codex_event(event)
    except Exception as e:
        say(f"[codex] dialog: skipped a line: {e}", sys.stderr)


async def stream_output(
    stream: StreamReader, prefix: str = "", dialog: DialogWriter | None = None
):
    """
    Reads from a stream line-by-line and prints it with a prefix, passing
    each line to `dialog` when there is one.
    This runs as a separate, concurrent task.
    """

    buf = b""

    while True:
        chunk = await stream.read(4096)
        buf += chunk
        line_sep = b"\n"
        while line_sep in buf:
            first_line, buf = buf.split(line_sep, maxsplit=1)
            line = first_line.decode(errors="replace").strip()
            say(f"{prefix} {line}")
            if dialog and line:
                record_dialog(dialog, line)
        if len(chunk) == 0:
            # EOF, prints whatever we have in buf
            line = buf.decode(errors="replace").strip()
            say(f"{prefix} {line}")
            if dialog and line:
                record_dialog(dialog, line)
            break


async def run_codex(dialog: DialogWriter, model_name: str):
    command_args = [
        "codex",
        "exec",
        "--dangerously-bypass-approvals-and-sandbox",
        "--json",
    ]

    prompt = task_prompt()
    dialog.write_init(
        task=project.metadata.id,
        cwd=str(project.source),
        model=model_name,
        agent="codex",
    )
    dialog.write_prompt(prompt)

    process = await asyncio.create_subprocess_exec(
        *command_args,
        cwd=project.source,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
    )

    if process.stdin:
        process.stdin.write(prompt.encode("utf-8"))
        await process.stdin.drain()
        process.stdin.close()

    assert process.stdout is not None
    assert process.stderr is not None

    stdout_task = asyncio.create_task(
        stream_output(process.stdout, prefix="[STDOUT]", dialog=dialog)
    )
    stderr_task = asyncio.create_task(stream_output(process.stderr, prefix="[STDERR]"))

    return_code = await process.wait()
    _ = await asyncio.gather(stdout_task, stderr_task)
    dialog.finish(return_code)
    say(f"[codex] exited with code {return_code}")
    return return_code


async def main():
    """
    Main function that configures and launches the Codex agent.
    Assumes MCP server is already running on http://localhost:3000/mcp
    """
    try:
        model_name = os.environ["SSE_MODEL_NAME"]
        base_url = os.environ["SSE_BASE_URL"]
        api_key = os.environ["SSE_API_KEY"]
    except KeyError as e:
        print(f"[codex] missing environment variable {e}", file=sys.stderr)
        return 1

    generate_config(api_key, base_url, model_name, "http://localhost:3000/mcp")

    dialog = DialogWriter()
    try:
        return await run_codex(dialog, model_name)
    except Exception as e:
        dialog.write_complete("error", message=str(e))
        raise
    finally:
        dialog.close()


def leave(status: int):
    """Exit with `status`, also when the log could not take everything that was printed."""
    for log in (sys.stdout, sys.stderr):
        try:
            log.flush()
        except OSError:
            # Python tries again when it exits, and would change the status to 120.
            _ = os.dup2(os.open(os.devnull, os.O_WRONLY), log.fileno())
    sys.exit(status)


if __name__ == "__main__":
    try:
        leave(asyncio.run(main()))
    except KeyboardInterrupt:
        print("killed")
