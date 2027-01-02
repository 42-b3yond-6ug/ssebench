---
outline: deep
---

# Architecture

SSEBench runs every agent × model × task combination in Docker, from images
built in layers. This page is the overview; the other concept pages go into
detail.

## System overview

```
ssebench CLI
   |  builds the image layers, creates a key for the run,
   |  starts the container
   v
+-- task container --------------------------------------------+
|  the entrypoint starts, in order:                            |
|    1. ssebench-daemon   build, PoC and test actions          |
|    2. MCP server        the test_patch tool                  |
|    3. agent             runs as the unprivileged user model  |
|    4. evaluator         grades the final source tree         |
+--------------------------------------------------------------+
   |                                    |
   |  result.json, dialog.jsonl,        |  LLM requests
   |  logs, source snapshot             |  from the agent
   v                                    v
results/                           LiteLLM proxy ---> model providers
```

## Docker image layers

The image for a run is built from four [layers](/concepts/image-layers), each
on top of the previous one.

### Base image

The toolchain for the task's language, shared by every task in that language:

- `generic-c`: compilers, LLVM and the usual C build tools;
- `generic-go`: the Go toolchain;
- `generic-rust`: the Rust toolchain;
- `generic-node`: the C toolchain and `install-node`, with which a TypeScript
  or JavaScript task installs the Node.js and package-manager versions its
  project pins;
- `generic-jvm`: JDK 8, 11, 17 and 21, Maven, and `install-maven` and
  `install-gradle`, with which a Java task pins another Maven or installs
  Gradle, for Java tasks;
- `generic-dotnet`: the .NET SDKs 8, 9 and 10 and the .NET 6 runtime, for C#
  tasks;
- `generic-python`: Python 3.12 with pip, and the C toolchain, for Python tasks;

plus git and common build utilities. The base images are defined in
`images/base-images/`.

### Case image

One per task, built from the `Dockerfile` in the task's folder:

- the project's source code at the vulnerable commit;
- its build dependencies;
- the task's files: its metadata, the build, run and test scripts, the
  proof-of-concept inputs, the report the agent receives, and the reference
  patch and tests used for grading.

### Tool image

The SSEBench runtime, added on top of the case image:

- the **entrypoint**, which starts and supervises everything else in the
  container;
- **`ssebench-daemon`**, which builds the project and runs its proofs of
  concept and tests, over a Unix socket and HTTP;
- the **Python SDK** (`sse`), which the other components use to talk to the
  daemon;
- the **MCP server**, which gives the agent the
  [`test_patch`](/reference/mcp-server) tool;
- the **evaluator**, which grades the result.

There is one tool layer for each [running mode](#running-modes).

### Agent image

The agent under test, built from the `Dockerfile` in `agents/<name>/` on top of
the tool layer: the agent itself and its configuration. The bundled agents also
include a wrapper that starts the agent with the task and records its session.

All images are named under one registry prefix, set with `SSEBENCH_REGISTRY`.

## LiteLLM proxy

Agents never talk to a model provider directly. Every LLM request goes through
a [LiteLLM proxy](/concepts/litellm-proxy) that runs next to the task
containers:

```
agent  --->  LiteLLM proxy  --->  model provider (Anthropic, OpenAI, Google, ...)
```

- **Any agent, any model.** The proxy serves both OpenAI-style and
  Anthropic-style APIs, so each agent uses its own client and the model is
  chosen by name.
- **One key per run.** Before each run, the CLI creates a proxy key that can
  use only the selected model, with a spending limit.
- **Cost tracking.** The spend of each run's key is recorded with its result.

The models the proxy offers are defined in `models/*.yaml`; see
[Add a model](/guides/add-a-model).

## Running modes

### Sandbox mode

The agent and the project run in the **same container**. This is the default.

```
+-- task container ----------------------+
|  agent  <-- edits, builds -->  project |
+----------------------------------------+
```

- The agent works on the project's files directly, with the task's toolchain
  at hand.
- **Use when** the agent can run in the task's environment, which is the case
  for the bundled agents.

### Sidecar mode

The agent and the project run in **separate containers**:

```
+-- agent container ---+          +-- task container ---+
|  agent               |          |  ssebench-daemon    |
|  MCP server          | <------> |  project toolchain  |
|  evaluator           |          |  task files         |
+----------------------+          +---------------------+
     \___ shared volumes: the source tree, the daemon's sockets ___/
```

- The source tree is shared between the two containers through a Docker
  volume. The agent edits the files directly, but builds and tests run in the
  task container, through the daemon. The task's files, including the
  reference patch, stay in the task container.
- **Use when** the agent needs dependencies that conflict with the task's
  environment, or to build one agent image for every task.

Sidecar mode is experimental. See [Sandbox and sidecar](/concepts/sandbox-and-sidecar).

## What happens during a run

1. **Select.** You choose a task, an agent, a model, a mode, and three
   settings: the [task kind](/concepts/task-kinds) (what the agent delivers),
   the [hint level](/concepts/hint-levels) (what the prompt reveals about the
   bug) and the [difficulty level](/concepts/difficulty-levels) (which checks
   the agent may run).
2. **Prepare.** The CLI starts the LiteLLM proxy if needed, creates a key for
   the run (a `detect` run graded by the judge also gets a key for its judge),
   and builds the image layers.
3. **Start.** The task container starts. Before it starts anything else, the
   entrypoint takes the agent's settings and the judge's settings from the
   results directory (see [Settings files](#settings-files)). Then it starts
   the daemon and the MCP server.
4. **Work.** The agent runs as the user `model` with a prompt built from the
   task, as far as the hint level allows, until it stops or reaches the
   timeout.
5. **Check.** While it works, the agent may call `test_patch` to build and test
   its work, within the limits of the difficulty level and the task kind.
6. **Grade.** The entrypoint ends the agent phase, and the evaluator grades a
   clean copy of the project with the agent's changes applied. It runs every
   check the task kind needs. See [Grading pipeline](/concepts/grading).
7. **Collect.** The grade, the agent's dialog, a snapshot of the source tree
   and the logs are written to `results/`, along with a summary of the run.
   See [Results format](/concepts/results).

## Benchmark integrity

The agent must not be able to find the answer instead of working it out. The
[integrity model](/concepts/integrity) describes the protections in full; three
of them shape the container itself.

### User isolation

In sandbox mode, the agent runs as the unprivileged user `model` (uid 1000),
the task's files are readable only by root, and the task's scripts run as a
third user, `sse-runner`:

```
Root only (neither the agent nor the runner can read them):
  /ssebench/config.yaml        task metadata
  /ssebench/diffs/             reference patch and hidden tests
  /ssebench/pocs/              proof-of-concept inputs
  /var/lib/ssebench/results/   the grade and the logs

Accessible to the agent (model):
  /src/<project>/              the project's source tree
  /home/model/                 the agent's home directory
  /tmp/sse-archive/            the agent's archive directory
  /run/ssebench-agent/         the agent's settings, read-only

The task runner (sse-runner) only:
  /var/lib/ssebench-runner/    a scratch copy of the project, per check
  /tmp/sse-<12 hex digits>     its private TMPDIR, new for each session
```

The agent gets the task through its prompt, and `test_patch` runs the checks
on its behalf; the daemon runs each check's scripts as `sse-runner` in a
scratch copy. During the agent phase the copies are made at the same path: Go keys
its build cache by path, so a `test_patch` after a small change compiles only what
changed. The path changes with each session and when a file that is not Go source
changes, since Go does not notice every change in C headers and assembly includes.
The tests themselves always run again. In grading each copy has a path of its own.

When the agent phase ends, the daemon kills the agent's processes and closes
the agent's source tree, archive and home to everyone but their owner.
Grading then reaches only a copy of `/ssebench-repo` with the agent's patch
applied, so a script must work from its working directory, not from
`/src/<project>`. See
[Task scripts run as a third, unprivileged user](/concepts/integrity#task-scripts-run-as-a-third-unprivileged-user).

### Settings files

Two kinds of run-specific settings travel from the CLI to the container as
files, not as environment variables or arguments, which every process of the
container could read:

- the agent's settings (`--agent-setting`, declared in the agent's
  `agent.yaml`) reach the agent as `/run/ssebench-agent/agent-settings.json`,
  a file that root creates afresh before anything starts;
- the judge settings of a `detect` run graded by the judge (the judge's
  model, key and budget) reach the evaluator alone, through a root-only file.

The entrypoint reads and deletes both files from the results directory before
it starts any other process. See [The judge's key](/concepts/integrity#the-judge-s-key).

### Git history reset

When the image is built, every `.git` directory in the project, including
those of submodules, is removed, and the tree is committed again as a single
commit:

```
$ git log --oneline
abc1234 buggy commit
```

So the fix can't be recovered with `git log`, `git blame` or `git diff`
against a later commit.

## Next steps

- [Tasks and datasets](/concepts/tasks-and-datasets)
- [Image layers](/concepts/image-layers)
- [Grading pipeline](/concepts/grading) and [Results format](/concepts/results)
- [Integrity model](/concepts/integrity)
- [MCP server](/reference/mcp-server): the `test_patch` tool
- [Dialog protocol](/reference/dialog-protocol): how agents report their
  session to the web UI
- [Add an agent](/guides/add-an-agent), [Add a task](/guides/add-a-task) and
  [Add a model](/guides/add-a-model): extend a run
- [Project structure](/contributing/project-structure): where each component
  lives
