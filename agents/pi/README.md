# pi

Runs the [pi coding agent](https://pi.dev) (`@earendil-works/pi-coding-agent`,
pinned in `runtime/package.json`) on a task, from the same blank configuration
in every run.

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
context window, output limit), and only its base URL points at the proxy. Any other model gets an OpenAI-compatible entry with
`reasoning_effort`, which the proxy maps to the provider's own parameter.

## Limits

Like the other agents, pi runs until it finishes or until shortly before its
time limit: the wrapper stops it 30 seconds (a tenth of `TIMEOUT` if less)
before `TIMEOUT`, so that the dialog and the session end properly, and exits
with 124. The proxy's budget for the run applies as for every agent.

When a model call fails because the provider is overloaded or the proxy
restarts, pi tries it again up to 6 times, over about two minutes, and then
ends with an error. Each try counts as a model call. When the provider keeps
refusing calls because of a rate limit, the proxy also retries each of them for
about 80 seconds, and pi gives up after about 12 minutes.

One more limit is off unless the run sets it with `--agent-setting`;
`agent.yaml` declares it:

| Setting | Limit | Exit status |
|---|---|---|
| `PI_MAX_CALLS` | Model calls; the call past the limit is never sent | 3 |

The wrapper reads it from `/run/ssebench-agent/agent-settings.json`, where the
entrypoint puts the run's settings, and passes it to `limits.ts`, a pi
extension that enforces it inside pi, before each model request of the agent
loop. Two things call the model outside that loop, so with the limit set the
wrapper turns them off: automatic compaction, which summarizes the session when
the context fills up, and prompt-cache warming (provider-level retries stay off
as well). A run that would have compacted then ends with the provider's
context-overflow error instead.

There is no cost limit: the proxy's budget for the run caps what it spends.

To cap a run at 100 model calls and 30 minutes:

```sh
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb \
  --agent pi --model glm-5.3-flash --timeout 1800 --agent-setting PI_MAX_CALLS=100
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

pi runs on a Node.js of its own, in `/opt/pi`, from the Node image that the
`Dockerfile` pins by digest. It is not on `PATH`, so the commands the agent runs
see the task's toolchain only, Node.js included.

## Bump pi

Change the version in `runtime/package.json`, then update the lockfile, which
pins every transitive dependency:

```sh
cd agents/pi/runtime
npm install --package-lock-only --ignore-scripts
```

pi pins some of its dependencies to exact versions. When one of those has a
known vulnerability, an `overrides` entry in `runtime/package.json` moves it to
a patched release; when you bump pi, drop each override that the new
version's own pin already reaches.
