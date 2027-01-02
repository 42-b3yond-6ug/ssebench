---
outline: deep
---

# Integrity and egress

This page covers the settings outside the task container that affect benchmark
integrity: the network a run container joins, and how to run several runs on
one host without them seeing each other's answers. The
[integrity model](/concepts/integrity) describes the protections inside the
container.

It applies to the local Docker setup. On a cluster, the
[Kubernetes backend](/deployment/kubernetes#egress) enforces the same two policies with
a NetworkPolicy for each run, which needs a network plugin that enforces policy.

## Networks

Every run has a Docker network of its own. All names start with the Compose
project of the [LiteLLM proxy](/concepts/litellm-proxy) (`COMPOSE_PROJECT_NAME`,
default `ssebench`):

| Network | Kind | Members |
|---|---|---|
| `<project>_default` | normal bridge, with internet access | the proxy and its database |
| `<project>_run_<hash>` | `internal`, with no route out of the host, or a normal bridge with `--egress open` | the proxy, and the one or two containers of the run |
| `<project>_agents` | `internal` | the proxy, and containers that you start on it by hand |

```
                     internet
                        ^
                        |
      <project>_default | (bridge)
   +--------------------+----------------------+
   |  litellm_db     litellm                   |
   +---------------+----+----+-----------------+
                   |         |
  <project>_run_A  |         |  <project>_run_B
   +---------------+---+ +---+-----------------+
   |  run A    litellm | | litellm      run B  |
   +-------------------+ +---------------------+
```

The proxy is on all of them, as `litellm`, so `SSE_BASE_URL=http://litellm:4000`
works everywhere. The database is on the default network only.

`ssebench run` makes the network just before the container starts and removes it with
the container; the network of a [kept container](#keeping-containers) stays with it.
One that an interrupted command left behind goes when a later run starts. When the
proxy's container is replaced, `ssebench proxy up` puts the new one on the network of
every run.

Docker has addresses for about 30 networks by default. SSEBench takes the addresses of
one of them and divides them among 16 runs or more, so it rarely needs a second. If
Docker has none left, the run fails with a message that says so: remove the networks
that nothing uses with `docker network prune`, or give Docker more with
[`default-address-pools`](https://docs.docker.com/reference/cli/dockerd/#daemon-configuration-file).

## Egress policies

`ssebench run --egress POLICY` chooses the kind of the run's network. The run
summary records the choice as `config.egress`.

### `restricted` (default)

The run's network is internal. From there its containers reach the LiteLLM proxy, at
`litellm:4000`, and each other in [sidecar mode](/concepts/sandbox-and-sidecar).

They do not reach the internet, and names outside Docker do not resolve. So
the agent cannot clone the upstream repository, read the advisory or the fix
commit, or download packages while it works. Everything a task needs to build
and test must be in its case image, and everything an agent needs when it
starts must be in its agent image.

### Agents without internet

The bundled agents are built for this. Each agent image installs its wrapper's
Python environment, with its interpreter, when it is built, and the wrapper
starts with `uv run --offline --no-sync`. The agents' command-line tools are
told not to reach for the internet:

| Agent | Setting | What it turns off |
|---|---|---|
| `claude-code` | `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL=1` | update checks, telemetry, error reports, release notes, plugin marketplace installs |
| `codex` | `check_for_update_on_startup = false`, `analytics.enabled = false`, `otel.metrics_exporter = "none"`, `features.plugins = false` in `~/.codex/config.toml` | update checks, analytics, usage metrics, the plugin catalogue sync |
| `opencode` | `OPENCODE_DISABLE_AUTOUPDATE`, `OPENCODE_DISABLE_MODELS_FETCH`, `OPENCODE_DISABLE_DEFAULT_PLUGINS`, `OPENCODE_DISABLE_LSP_DOWNLOAD`, set for the agent's server and for the one the entrypoint starts | update checks, the models.dev catalogue, default plugin installs, language server downloads |
| `pi` | `PI_OFFLINE=1`, `PI_SKIP_VERSION_CHECK=1`, `--offline`, and `enableAnalytics` off in `~/.pi/agent/settings.json` | start-up network operations, the version check, analytics |

The tools' own downloads happen when the images are built: Claude Code and
OpenCode are fetched by version and checked against a SHA-256, Codex is
installed from npm by version, pi is installed from npm with a lockfile, and
the sandbox tool layer also carries what OpenCode would otherwise download at
run time: ripgrep for its `grep` and `glob` tools, fetched by version and checked
against a SHA-256, and its plugin SDK, installed from npm with a lockfile.

`tests/agents` checks it: it runs every agent, in each mode it supports, on an
internal network whose only other member is a stub of the proxy that answers
every model call with "I'm done.", and requires that the agent starts, makes a
model call, finishes cleanly and is graded. For Claude Code, Codex, OpenCode and
pi, the stub also calls the agent's built-in tools, which must search, read,
write and edit the source tree as `model`:

```sh
make -C images/base-images generic-go
uv run pytest tests/agents -m agents
```

An agent you add should pass it too.

### `open`

The run container joins `<project>_default`, the normal bridge with internet
access that the proxy is also on. Use it only for tasks that need the network
at test time. The agent can then reach the upstream project, its history and its
fix, so results from open runs are not comparable with restricted ones; filter
on `config.egress` when you aggregate results.

### Agents work without web search

A run measures what the agent does with the repository, so the agents in
`agents/` have no web search, under both policies:

| Agent | Turned off | Setting |
|---|---|---|
| Claude Code | `WebSearch`, `WebFetch` | `permissions.deny` |
| Codex | web search | `web_search = "disabled"` |
| OpenCode | `webfetch`, `websearch` | `permission` |
| pi | nothing; it has no web tool | |

`tests/agents` checks the requests of each agent: none may turn on a tool that
runs at the provider, and a model that calls a search anyway gets an error.

Up to SSEBench 1.2, the web tools of Claude Code, Codex and OpenCode were on,
so results of these agents from before and after the change are not fully
comparable.

### What the restricted policy does not cover

- **Requests through the proxy.** The proxy forwards the agent's requests to the
  model provider, outside this network. The per-run key limits which model the
  agent may use, how much it may spend and [which routes of the
  proxy](/concepts/litellm-proxy#one-key-per-run) it may call. SSEBench's own
  proxy also [refuses](/concepts/litellm-proxy#the-stack) a request that turns
  on a tool of the provider, such as web search, or that names an image or a
  document by its URL. A LiteLLM proxy of your own needs [SSEBench's
  file](/concepts/litellm-proxy#the-stack) for that, and to hold a run to its
  model and its budget.
- **The shared proxy.** All runs of a Compose project use one proxy, which is on
  the network of each. What an agent can make the proxy do can therefore affect
  other runs, for example by overloading it. Use a separate Compose project for
  each experiment, as below, if that matters.
- **The host's kernel.** The network policy does nothing against an escape
  from the container itself.

## Running experiments side by side

Each Compose project has its own proxy, database and networks. To keep
experiments apart, give each one its own project and port, in the environment
or in `.env`:

```sh
COMPOSE_PROJECT_NAME=exp-a LITELLM_PORT=4001 uv run ssebench run ...
COMPOSE_PROJECT_NAME=exp-b LITELLM_PORT=4002 uv run ssebench run ...
```

The runs of the two then share no proxy. Each project keeps its keys and spend in
its own database volume,
`<project>_postgres_data`. Results go to `results/` under the working
directory, so run each experiment from its own
[working directory](/reference/cli#working-directory) if they may run the same
task, model and agent.

## Keeping containers

`--keep-container` keeps the run container running after grading, so you can
inspect it or watch it in the [web UI](/webui/). Its daemon keeps serving its API
on port 4263, to the host and on the run's own network, where no other run is.
Remove kept containers when you are done with them:

```sh
docker ps --filter label=ssebench.webui=true
docker rm --force <container>
```

## Checking a deployment

- While a run with restricted egress is in progress, this prints `true`:

  ```sh
  docker network ls --filter label=ssebench.run-network --format '{{.Internal}}'
  ```

- The run summary's `config.egress` tells which policy a run had.
- The [integrity bypass suite](/concepts/integrity#testing-the-protections)
  checks, among the other protections, that a container on an internal
  network cannot reach the internet.
- `tests/agents` checks that each bundled agent works with no internet; see
  [Agents without internet](#agents-without-internet).

## Next steps

- [Integrity model](/concepts/integrity)
- [LiteLLM proxy](/concepts/litellm-proxy)
- [Local stack](/deployment/compose)
