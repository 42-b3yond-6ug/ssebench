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
context window, output limit), and only its base URL points at the proxy, as
govuln-gym does. Any other model gets an OpenAI-compatible entry with
`reasoning_effort`, which the proxy maps to the provider's own parameter.
Either way pi counts the cost at the prices the proxy charges the run.

## Limits

Like the other agents, pi runs until it finishes or until shortly before its
time limit: the wrapper stops it 30 seconds (a tenth of `TIMEOUT` if less)
before `TIMEOUT`, so that the dialog and the session end properly, and exits
with 124. The proxy's budget for the run applies as for every agent.

Two more limits are off unless the run sets them with `--agent-setting`; `agent.yaml` declares them:

| Setting | Limit | Exit status |
|---|---|---|
| `PI_MAX_CALLS` | Model calls; the call past the limit is never sent | 3 |
| `PI_MAX_COST_USD` | The cost of the calls, from pi's token counts at the proxy's prices; the response that reaches it runs none of its tool calls | 3 |

`limits.ts`, a pi extension, enforces them inside pi, before each model request
of the agent loop. Two things call the model outside that loop, so with either
limit set the wrapper turns them off: automatic compaction, which summarizes the
session when the context fills up, and prompt-cache warming (provider-level
retries stay off as well). A run that would have compacted then ends with the
provider's context-overflow error instead. Of govuln-gym's 849 pi runs, 2
compacted, both on n8n; none warmed the cache. A cost limit needs the proxy's
prices for the model; the wrapper refuses to start without them, and counts a
cache rate the proxy lacks at the input rate, as the proxy does. The cost limit
is approximate: pi can count less than the proxy books, about 20% less in a GLM
5.3 Flash run (likely cached tokens), so the proxy's budget for the run stays the
hard limit. A model whose proxy prices change with the request, such as
Gemini 3.1 Pro above 200k input tokens, cannot have a cost limit either: pi
counts flat rates, so the wrapper refuses it.

govuln-gym ran pi with 100 calls, 1 USD and 1800 seconds:

```sh
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb \
  --agent pi --model glm-5.3-flash --timeout 1800 \
  --agent-setting PI_MAX_CALLS=100 --agent-setting PI_MAX_COST_USD=1
```

Grading takes whatever pi left in the source tree, as after any other stop.
Otherwise the wrapper exits with 0 when pi finished, 1 when the model's last
response was an error or was cut off at its output limit (pi retries transient
errors first), and pi's own status when pi failed.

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
