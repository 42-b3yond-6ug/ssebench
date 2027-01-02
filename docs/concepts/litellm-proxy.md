---
outline: deep
---

# LiteLLM proxy

Agents never call a model provider directly. Every model request from a run
goes through a local [LiteLLM](https://docs.litellm.ai/) proxy, which
translates it for the provider of the chosen model. This is what lets any
agent run with any model: the agent speaks the API it was written for, and the
model is only a name.

```
                                 +-- Compose project (default: ssebench) ---------------+
run container                    |                                                      |
  agent                          |   litellm  :4000  ------------------->  providers    |
    SSE_BASE_URL=http://litellm:4000     |  master key, provider keys     (Anthropic,   |
    SSE_API_KEY=<run key>  ----------->  |  model list from models/        OpenAI,      |
    SSE_MODEL_NAME=<model>       |       v                                 Google, ...) |
                                 |   litellm_db (Postgres)  keys, budgets, spend        |
                                 +------------------------------------------------------+
ssebench CLI (host) --- http://localhost:$LITELLM_PORT, master key: create key, read spend
```

## The stack

The proxy runs as a Docker Compose stack, `deploy/compose/docker-compose.yaml`,
with two services:

| Service | Image | Role |
|---|---|---|
| `litellm` | `$SSEBENCH_REGISTRY/litellm:<version>`, built from `images/litellm/` | The proxy. It publishes port 4000 on the host as `LITELLM_PORT` (default 4000), on `127.0.0.1` unless `LITELLM_BIND` says otherwise. |
| `litellm_db` | `postgres:16` | LiteLLM's database: the per-run keys, their budgets and their spend. Its data is in the `postgres_data` volume, which `down` keeps. |

The proxy image changes four things in LiteLLM, with
`images/litellm/ssebench_proxy.py` and `MAX_IMAGE_URL_DOWNLOAD_SIZE_MB=0`:

- **It takes no URL of an image or a document,** and downloads none itself. The
  proxy or the provider would open it, so an agent without internet could read
  pages or send data out. Send the content itself, as a `data:` URL.
- **It takes only model calls it knows.** A call to `/chat/completions`,
  `/v1/messages` or `/responses` may have the fields and the tool types that
  `CALLS` in that file lists: what the bundled agents send, and what else a plain
  call needs. To any other, such as a list of fallback models or a web search at
  the provider, it answers 403 and names the field. It ignores the query and
  every header that LiteLLM would read a setting from, and refuses WebSocket
  connections.
- **It counts a key's open calls together.** LiteLLM sets aside what an open call
  may cost, by the output limit that the call names. A key can have one open call
  that names none. To the others the proxy adds the model's own output limit; for
  a model whose limit LiteLLM does not know, they wait for the first to end. A
  call for which the budget has no room only because of other open calls of the
  key waits for them, so an agent whose subagents call side by side is slowed
  down and not refused. An agent that makes one call at a time sees no
  difference. A call for several answers (`n`) is refused.
- **It limits the size of requests.** A model call may have 32 MiB and any other
  request 1 MiB. Requests that are open at the same time may take about 768 MiB
  of memory for one client, which is an address and not a key, and 2 GiB in all.
  Others wait up to a minute and then get a 503. The longest session that a
  context of a million tokens can hold fits. The Compose file and the Helm chart
  give the container 4 GiB.

**Your own LiteLLM proxy needs the same file.** Without it, SSEBench cannot hold a
run to its model, its budget and its network policy there, and one run can disturb
the others. Put the file on the proxy's `PYTHONPATH`, and set
`LITELLM_WORKER_STARTUP_HOOKS=ssebench_proxy:install` and
`MAX_IMAGE_URL_DOWNLOAD_SIZE_MB=0` in its environment.

The proxy reads `LITELLM_MASTER_KEY` and the Postgres password from the
environment, and the provider keys from `.env` in the repository root.
`just setup` generates the two secrets; you add the provider keys. See
[Environment variables](/reference/environment#on-the-host).

The Compose project is `COMPOSE_PROJECT_NAME` (default `ssebench`). Its
containers, networks and volume carry that name, so stacks with different
names and ports run side by side on one host. The proxy is on
`<project>_default`, a normal bridge through which it reaches the providers, and on
the network of every run, which is internal by default. See [Integrity and egress](/deployment/integrity-and-egress).

## Starting and stopping

| Command | Does |
|---|---|
| `ssebench proxy up`, `just launch` | Build the proxy image if it is missing or out of date, start the stack, and wait up to three minutes for `/health/liveliness` to answer. If the proxy has to restart, it first waits for the runs in progress, however long they take. |
| `ssebench proxy build` | Only build the image, if it is missing or out of date. |
| `ssebench proxy down`, `just stop` | Stop the stack and remove its containers and networks. The database volume is kept. Refused while runs in progress use the proxy. |
| `--rebuild` | With `up` or `build`: rebuild the image even if it is current. |
| `--force` | With `up`: restart a proxy whose configuration changed without waiting for the runs in progress. With `down`: stop the stack although runs in progress use it. |

You rarely need these: `ssebench run` runs the equivalent of `proxy up` before
every run. `ssebench doctor` checks whether the proxy answers.

Docker restarts a proxy that crashes, so an agent that keeps trying goes on after
a pause. It does so five times in the container's life, however long the proxy
worked in between. After the sixth crash the proxy stays down until the next
`ssebench run` or `ssebench proxy up` starts it and the count begins again.

## The model list

The models the proxy offers are defined in `models/*.yaml`, one file per
provider. Each entry gives the name that `--model` uses and LiteLLM's
parameters for it:

```yaml
- model_name: claude-sonnet-4-6
  litellm_params:
    model: anthropic/claude-sonnet-4-6
    api_key: os.environ/ANTHROPIC_API_KEY
  model_info:
    input_cost_per_token: 3.0e-06
    output_cost_per_token: 1.5e-05
```

The list is **baked into the proxy image**. When the image is built,
`images/litellm/config_gen.py` merges every `.yaml` and `.yml` file in `models/`
into LiteLLM's configuration, `/litellm-config.yaml`, together with the master
key and a few global settings (a 600-second request timeout, dropping or
adapting request parameters a provider does not support, [retries of
rate-limited calls](#rate-limits), and [prompt caching for Claude
models](#prompt-caching)). So a change to
`models/` takes effect only once the image is rebuilt.

The CLI does that for you. It hashes `models/*.yaml`, `models/*.yml` and the
files in `images/litellm/`, and stores the hash in the image's
`ssebench.litellm-config` label. `proxy up`, `proxy build` and `ssebench run`
compare the label with the current files and rebuild the image when they
differ. `proxy up` and `ssebench run` then recreate the proxy container; `proxy
build` leaves it alone. The published image
carries the same label, computed from the files it was built from, so a pulled
image that matches your `models/` is used as it is. Provider keys are not
part of the image: after changing them in `.env`, run `just launch` so the
proxy restarts with them.

A restart makes the model calls of every agent at work fail. So when `models/`
or `.env` changed while runs are in progress, `proxy up` and `ssebench run` name
those runs and wait until they end; new runs wait too. Kept containers that have
their grade do not count. To restart the proxy at once, and lose those runs, run
`ssebench proxy up --force`.

The `model_info` costs are what the proxy charges each run's key, even when the
provider returns a cost of its own, so keep them in line with the provider's
prices. To add a model, see [Add a model](/guides/add-a-model).

## One key per run

Before each run, `ssebench run` uses the master key to:

1. check the model: `models/*.yaml` must define it, or the run stops before
   the proxy starts with `Unknown model '<name>'` and the list of defined
   models; and the proxy must list it (`GET /models`);
2. create a new LiteLLM user that may use **only that model**, with a budget of
   10 US dollars (`POST /user/new`), and a key for it with the same limits that
   may call **only the routes agents need** (`POST /key/generate`).

LiteLLM has many more routes, and some of them lead out of a run that has no
internet: they download a URL for the caller, hand a request to a provider as it
is, or serve other things than model calls. The run's key may call these:

| Route | For |
|---|---|
| `/v1/chat/completions`, `/chat/completions` | The OpenAI Chat Completions API |
| `/v1/responses`, `/responses` | The OpenAI Responses API |
| `/v1/messages` | The Anthropic Messages API, with `/v1/messages/count_tokens` |
| `/v1/models`, `/v1/model/info` | The run's model, and the provider's model behind it |

Every other route that needs a key answers 403, except the key's own spend log.
If the proxy does not confirm the list when it makes the key, the run stops
before it starts.

The key goes into the run container; the master key never does. After the run,
the CLI reads the user's spend (`GET /user/info`) and records it as `spend` in
the [run summary](/concepts/results#the-summary). Since every run has its own
user, that is exactly what the run cost. When the proxy does not report it for a
minute and a half, `spend` is `null`: unknown, not free.

The proxy books the cost of finished calls every few seconds. So that `spend`
includes the last ones, the container of a run with a model stays until 10
seconds after the agent, or the last plugin with `llm: true`, has ended. Grading
counts towards that, and a run without a model does not wait. An agent that was
stopped at its time limit, or that failed, can leave a call behind, which the
proxy books only when the provider has finished it. In such a run the 10 seconds
start after grading. `spend` can miss a call that an agent left behind and then
ended normally. Before SSEBench
1.3 the proxy took up to about 20 seconds, so the `spend` of a run that was
graded quickly can miss the calls of its last seconds.

A `detect` run graded by the judge (`--detect-grader judge`) has a second
user and key, for the judge. It may use only the judge model (`--judge-model`), may
call only `/chat/completions`, and has its own budget (`--judge-budget`, 0.50 US dollars by default). The agent never gets
this key: the CLI hands it to the evaluator alone, through a root-only file
(see [The judge's key](/concepts/integrity#the-judge-s-key)). Its cost is
recorded apart from the run's, as `judge_spend`.

## Rate limits

A provider refuses calls with status 429 when your key sends too many requests
or tokens in a minute. Runs that work at the same time share the key's limit, so
this is likeliest when you start many at once.

The proxy sends a refused call again, up to 12 times in about 80 seconds, and the
agent only sees a slow answer. If the provider asks for a pause of at most a
minute, the proxy waits that long before each of these tries, so one call can
take several minutes: 12 pauses of 20 seconds are 4 minutes.

If the limit lasts longer, the agent gets the 429. Claude Code, OpenCode and pi
then try again themselves, and each of their tries goes through the proxy's
retries again; pi gives up after about 12 minutes. Codex gives up at once and its
run ends. The time spent waiting counts towards the agent's time limit.

The proxy does not always notice that an agent is gone. After you stop a run, it
can go on for up to about 75 seconds with a call that was waiting, and the
provider can still answer and bill it. The run's recorded spend leaves that out.

### An account without credit

OpenAI answers 429 when the account has no credit left too, and the proxy cannot
tell that from a rate limit. A run on such an account therefore takes long to
end: about a minute and a half with Codex and pi, 10 minutes with OpenCode and 18
with Claude Code. If you suspect it, check the provider's billing page instead of
waiting. Anthropic answers 400, which the proxy does not retry.

A run that fails because the credit ran out is recorded as an
[`error`](/concepts/grading#the-result), not as `failed`. To be sure, the CLI
makes one small model call after such a run, which costs a fraction of a cent if
the account does have credit. The run's recorded spend leaves that call out.

## Prompt caching

An agent sends its whole conversation with every model call. Providers charge
much less for the part they have cached from an earlier call. Most cache on
their own, but Claude models cache only up to the places that a request marks.

Claude Code and OpenCode set these marks themselves, and the proxy leaves their
requests as they are. pi, Codex and [the judge](/concepts/grading#the-judge) set
none, so for the models in `models/anthropic-claude.yaml` the proxy marks the
system prompt and the last message. Codex sends its instructions as `developer`
messages, so only its last message is marked. The marks are not part of the
prompt, so the model reads the same text.

Claude looks for a cached prompt at most 20 blocks before a mark. When one turn
adds more, such as 10 tool calls at once with their results, pi still reads its
system prompt from the cache, but Codex pays for writing the whole prompt again.

Writing to the cache costs 25% more than plain input, so a run of a single call
gets more expensive, and so does a call that comes more than five minutes after
the one before it, when the cached prompt has expired. The cache belongs to the
provider key, so a run that starts right after another one on the same task can
cost a little less. If every call of a long session missed the cache, the
session would cost about 25% more than without the marks.

SSEBench 1.2 and earlier did not set the marks. The costs of pi and Codex on
Claude models (`spend`), and of a judge on a Claude model (`judge_spend`), cannot
be compared with those runs, and neither can how far a run gets on its budget:
in a test with recorded pi calls and calculated prices, $1 lasted for 79 calls
of Claude Sonnet 5.5 instead of 23.

To turn it off, set `enable_anthropic_prompt_caching` to `False` in
`images/litellm/config_gen.py` and run `just launch`, which rebuilds the proxy
image. The published package has no setting for this: clone the repository,
change the file there and run `ssebench` from the clone.

## What the agent gets

The run container gets three variables:

| Variable | Value |
|---|---|
| `SSE_BASE_URL` | `http://litellm:4000`, the proxy by its service name on the Compose network |
| `SSE_API_KEY` | The run's key |
| `SSE_MODEL_NAME` | The model name, as in `models/*.yaml` |

LiteLLM serves both an OpenAI-compatible API (`/v1/chat/completions`,
`/v1/responses`) and an Anthropic-compatible one (`/v1/messages`), so each
agent keeps its own client and is only pointed at the proxy:

| Agent | Configuration |
|---|---|
| `claude-code` | `ANTHROPIC_BASE_URL=$SSE_BASE_URL`, `ANTHROPIC_AUTH_TOKEN=$SSE_API_KEY`, and the model name for every model slot |
| `codex` | A model provider with base URL `$SSE_BASE_URL` and the Responses API, keyed by `SSE_API_KEY` |
| `opencode` | An OpenAI-compatible provider at `$SSE_BASE_URL/v1` |
| `pi` | An OpenAI-compatible provider at `$SSE_BASE_URL/v1`; for a model in pi's own catalog, that model's provider and settings, as the proxy's `/v1/model/info` names it; for any other, the context window from LiteLLM's model table and pi's catalog |
| `dummy` | Makes no model calls |

An agent of your own does the same; see [Add an agent](/guides/add-an-agent)
and the [container contract](/guides/extension-points#environment-variables).

## Next steps

- [Add a model](/guides/add-a-model): define another model or provider
- [Integrity and egress](/deployment/integrity-and-egress): what else a run
  container can reach
- [CLI](/reference/cli#ssebench-proxy): `ssebench proxy`
