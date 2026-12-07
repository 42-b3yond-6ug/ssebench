---
outline: deep
---

# Export to Harbor

`ssebench dataset export --format harbor` writes a dataset's tasks in the task
format of [Harbor](https://github.com/laude-institute/harbor), so that
Harbor's agents can run them and Harbor's verifier grades them with
SSEBench's own grader. Harbor has no run-time settings for a task, so each
task kind and hint level of a task becomes a Harbor task of its own, at one
difficulty level for the whole export.

## Export a dataset

You need Docker with buildx and a checkout on which `just setup` has run.
Harbor itself is needed only to run the result; the export was tested with
Harbor 0.27.0.

```sh
uv run ssebench dataset export datasets/pilot --format harbor --out harbor-pilot --build
```

`--build` builds each task's case image and SSEBench tool image, which the
exported tasks run on; leave it out when they are already built. Filters are
optional and repeatable: `--task`, `--task-kind` and `--hint-level` pick what
to export, and `--difficulty` (default 2) sets which checks the agent's tools
run. The [CLI reference](/reference/cli#ssebench-dataset-export) lists every
option.

The export is deterministic: exporting again into the same directory replaces
the earlier export and keeps its task names.

## What it writes

```text
harbor-pilot/
├── export.json                  # the index: dataset version, difficulty, seed, every task
├── gjson-196-bf4efcb--repair--h5/
└── ssebench-<20 hex digits>/    # one task below hint level 5
    ├── task.toml
    ├── instruction.md
    ├── environment/
    │   ├── Dockerfile           # the agent's container
    │   └── docker-compose.yaml  # adds the grader beside it
    ├── tests/                   # the verifier: Dockerfile, test.sh, grade.py, task.json
    └── solution/                # solve.sh and the reference: patch, PoC or finding
```

Below hint level 5 the agent must not learn which task it is solving, and
Harbor names a trial's containers, Compose project and log directories after
the task's directory, so those directories get opaque names. `export.json`
maps them to the tasks; it holds the seed of the names, so keep it, and keep
it out of the agent's reach. At hint level 5 the prompt reveals the task
anyway, and the directory is named `<task>--<kind>--h5`.

`instruction.md` is the prompt that an SSEBench run of the same kind and hint
level gives, from the same prompt builder.

## Run the tasks

Run one task or the whole export with Harbor's CLI:

```sh
harbor run -p harbor-pilot -a oracle
harbor run -p harbor-pilot/<task directory> -a <agent> -m <model>
```

The `oracle` agent runs `solution/solve.sh`, which leaves the reference
deliverable where an agent leaves its own, so every task scores 1; Harbor's
`nop` agent, which does nothing, scores 0.

A `detect` task is graded by VulnGym's location match, which needs no key and
no network. To grade findings with the LLM judge instead, export with
`--detect-grader judge` and set the judge's key where Harbor runs, by default
an [OpenRouter](https://openrouter.ai) key for `google/gemini-3.8-flash`:

```sh
export SSEBENCH_JUDGE_API_KEY=<key>
```

Harbor passes it to that task's verifier and to no other container; no
exported file holds it. Harbor asks before it reads a variable from your
environment; `-y` answers yes. `--judge-model`, `--judge-base-url` and
`--judge-budget` choose another OpenAI-compatible judge at export time, and
`--line-tolerance` the location match's tolerance.

The agent's container has no network outside the agent's phase, and during it
only the hosts that Harbor adds for the agent's model. Harbor installs most of
its agents at setup, which needs the network: allow the hosts the agent's
installer needs with `harbor run --allow-environment-host <host>`. They stay
open after the agent's phase, while what the agent left running still runs,
so never allow a host that serves source code, such as `github.com` or a
package registry of the task's language. Terminus agents need no setup
network: the agent's image has tmux.

## How a task runs

Each trial runs three containers, all from the task's SSEBench tool image:

- **main**, the agent's: the tool image without what SSEBench keeps root-only
  (the task's config, scripts, reference patch, hidden tests, proofs of
  concept, reports and hints, and the pristine source), without the daemon,
  the evaluator and the entrypoint. The agent runs as the unprivileged
  `model` user.
- **grader**, beside it: the entrypoint in `harbor` mode runs the daemon and
  the MCP server, which give the agent its check tools (`test_patch`,
  `test_exploit`, `check_finding`) as an SSEBench run does, gated by the
  export's [difficulty level](/concepts/difficulty-levels). The agent's
  source tree and archive are volumes the two containers share; the grader
  shares the agent's network namespace, so its tools obey the agent's
  network policy.
- **verifier**, after both have stopped: a fresh container that grades.

When the agent has finished, Harbor stops main, then a collect hook asks the
grader to end the agent phase and capture the deliverable, as the SSEBench
evaluator reads it. Harbor hands the capture to the verifier, which replays it
through SSEBench's entrypoint and evaluator on a pristine tree, offline:

| Kind | Deliverable | Graded as in SSEBench |
|---|---|---|
| `repair` | the agent's diff against the task's base commit | build, proofs of concept, the project's tests and the hidden tests, on a pristine copy with the diff applied |
| `exploit` | `/tmp/sse-archive/exploit/<name>` | the run script's verdict on the vulnerable build, a random decoy and the patched build |
| `detect` | `/tmp/sse-archive/finding.json` | the export's [grader](/concepts/grading#grading-a-finding) against the reference finding: the location match, offline, or the judge, with the same rubric and threshold, whose host is the only one the verifier reaches |

A passed grade is reward 1 and a failed one 0. A trial that SSEBench could not
grade, such as a build that timed out, gets no reward: Harbor records a
verifier error. The verifier keeps SSEBench's `result.json` and logs in the
trial's `verifier/ssebench/`.

## Differences from SSEBench runs

- **Agents come from Harbor.** Their prompts, tools and harnesses differ from
  SSEBench's agents, so their scores are not comparable with SSEBench runs.
- **Grading runs twice as long.** The verifier builds the project again from
  scratch, as SSEBench's evaluator does, after the agent's container is gone.
  `--verifier-timeout` (default one hour) must cover that build and every
  check. A container short of resources can stall until that timeout rather
  than fail: Wireshark's pilot task ran past two hours with `--cpus 16
  --memory-mb 32768` and graded in 11 minutes with `--cpus 32 --memory-mb
  65536`.
- **`GOMAXPROCS` follows `--cpus` in the grader and the verifier only.**
  Their entrypoint sets it to the CPU limit, as in SSEBench runs. The agent's
  container starts without the entrypoint, so Go before 1.25 there sizes
  itself by the host's cores.
- **The network is Harbor's.** Harbor's egress policy replaces SSEBench's
  internal network and LiteLLM proxy; the agent calls its model directly.
  Harbor refuses a task whose policy its environment cannot enforce, such as
  Docker on a kernel without nftables. It checks with a container that has
  30 seconds to run, so on a busy Docker host it can refuse a trial it would
  run later: run it again. The export was tested with Harbor's Docker
  environment.
- **Names resolve in the agent's container.** Harbor's Docker egress control
  filters connections, not DNS: the agent can look up any name, though it
  cannot connect to it, so it could trade data with a DNS server of its own.
  The grader and the verifier set their name service to `/etc/hosts` only,
  so, as in an SSEBench run container, the system's name lookups find no
  outside name there and a project's network tests skip as they do in
  SSEBench. A program that sends its own DNS queries still gets answers, and
  its tests may still fail. The verifiers of judged `detect` tasks keep their
  name service to reach the judge.
- **Port 12345 is taken.** Harbor's egress proxy listens on it in the network
  namespace of the agent, the grader and the verifier, so a project test that
  expects nothing there, such as some of Open Policy Agent's, fails.
- **Some protection is Harbor's.** The trial's files on the host, its
  artifacts and how it passes the judge's key to the verifier are Harbor's
  to keep; SSEBench's [integrity model](/concepts/integrity) covers what
  happens inside the containers.

The bypass tests in `tests/integrity/harbor/` attack an exported task from
the agent's container; see [Testing](/contributing/testing).

## Why keep SSEBench format as the source

- **One source for every variant.** A task's three kinds, six hint levels and
  five difficulty levels all come from one folder; the export writes the
  combinations Harbor needs.
- **Integrity is built in.** Hidden files are root-only, grading runs on a
  pristine copy, the exploit decoy is random and task IDs are opaque below
  hint level 5.
- **Tasks are checked.** `ssebench dataset validate` and `verify` prove each
  task, and the manifest and `images.lock.json` pin what was verified.
- **Runs are inspectable.** The web UI shows each SSEBench run's dialog,
  patch and grade.
- **Harbor tasks are generated.** Edit the SSEBench task and export again;
  never edit an exported task by hand.
