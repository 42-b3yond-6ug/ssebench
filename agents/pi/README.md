# pi

Runs the [pi coding agent](https://pi.dev) (`@earendil-works/pi-coding-agent`
1.6.1) on a task, the way govuln-gym runs it, so that the results of the two
harnesses compare.

```sh
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb \
  --agent pi --model glm-5.3-flash
```

## What it runs

`pi-sse/main.py` starts pi in JSON mode in the project's source tree, with the
task prompt from `sse.prompt.task_prompt()` on standard input. pi keeps its
default tools (`read`, `bash`, `edit`, `write`) and gets the MCP server's
`test_patch` as `mcp__ssebench__test_patch`. It starts from the same blank
configuration in every run: `--no-context-files`, `--no-skills`,
`--no-prompt-templates`, `--no-themes`, `--no-approve` and `--offline`, and the
thinking level is pi's default.

The model is the run's model at the LiteLLM proxy. The wrapper asks the proxy
which model serves it (`GET $SSE_BASE_URL/v1/model/info`, which the run's key
may read for its own model). When pi's model catalog has that model as a Chat
Completions model, such as `openrouter/z-ai/glm-5.3-flash`, the run's model
joins the catalog's provider with the catalog's settings (reasoning format,
context window, output limit, prices), and only its base URL points at the
proxy, as govuln-gym does. Any other model gets an OpenAI-compatible entry with
`reasoning_effort`, which the proxy maps to the provider's own parameter.

## Limits

The wrapper stops pi (and the commands it started) at the first of:

| Limit | Value | Exit status |
|---|---|---|
| Model calls (pi's turns) | 100 | 3 |
| Cost, as pi counts it from its catalog's prices | 1.00 USD | 3 |
| Time | 30 seconds (a tenth of `TIMEOUT` if less) before `TIMEOUT` | 124 |

The call and cost limits are govuln-gym's defaults; pass `--timeout 1800` for
its time limit. Grading takes whatever pi left in the source tree, as after any
other stop. Otherwise the wrapper exits with 0 when pi finished, 1 when the
model's last response was an error (pi retries transient errors first), and
pi's own status when pi failed.

## What it records

In the run's `archive/`:

| File | Content |
|---|---|
| `dialog.jsonl` | The session in the [dialog protocol](../../docs/reference/dialog-protocol.md), for the web UI |
| `pi-events.jsonl` | pi's JSON event stream, without the streaming `message_update` deltas that `message_end` repeats |
| `pi-sessions/` | pi's own session file |

## Node.js

pi runs on a Node.js of its own, in `/opt/pi`, built on
`node:24.22.3-bookworm-slim` pinned by digest. It is not on `PATH`, so the
commands the agent runs see the task's toolchain only, Node.js included.

## Bump pi

Change the version in `runtime/package.json`, then update the lockfile, which
pins every transitive dependency:

```sh
cd agents/pi/runtime
npm install --package-lock-only --ignore-scripts
```
