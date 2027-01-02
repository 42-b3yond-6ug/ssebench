---
outline: deep
---

# Export to Harbor

`ssebench dataset export --format harbor` writes a dataset's tasks in the task
format of [Harbor](https://github.com/harbor-framework/harbor), so that
Harbor's agents can run them and Harbor's verifier grades them with
SSEBench's own grader. Harbor has no run-time settings for a task, so each
task kind and hint level of a task becomes a Harbor task of its own, at one
difficulty level for the whole export.

This page takes you from a checkout to graded Harbor trials: install Harbor,
export a dataset, check the export with Harbor's `oracle` and `nop` agents,
run a real agent and read the results. It was tested with Harbor 0.28.0 and
its Docker environment.

## Before you start

- Linux with Docker 28 or newer and buildx. Harbor enforces each task's network policy
  with nftables, so the kernel needs them.
- A checkout on which `just setup` has run.
- Disk: a task's images take 1 to 11 GB, and each trial's verifier builds the
  project again in a container of its own, which can write several more GB
  while it runs. Building also leaves BuildKit cache behind after the images
  are removed.

## Install Harbor

```sh
uv tool install harbor==0.28.0
harbor --version
```

Harbor sends usage telemetry unless `HARBOR_TELEMETRY=0` is set in its
environment:

```sh
export HARBOR_TELEMETRY=0
```

## Export a dataset

```sh
uv run ssebench dataset export datasets/pilot --format harbor --out harbor-pilot --build
```

`--build` builds each task's case image and SSEBench tool image, which the
exported tasks run on; leave it out when they are already built. The case
images start from SSEBench's published base images, which Docker pulls; with
`SSEBENCH_REGISTRY` set to a prefix of your own, build them first with
`just base-images`. Filters are optional and repeatable: `--task`,
`--task-kind` and `--hint-level` pick what to export, and `--difficulty`
(default 2) sets which checks the agent's tools run. `--cpus` and
`--memory-mb` cap each container of a trial. The
[CLI reference](/reference/cli#ssebench-dataset-export) lists every option.
The examples below use one pilot task, which has a `repair` variant at hint
levels 0 and 5:

```sh
uv run ssebench dataset export datasets/pilot --format harbor --out harbor-gjson \
  --task gjson-196-bf4efcb --cpus 8 --memory-mb 16384 --build
```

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
    ├── tests/                   # the verifier: Dockerfile, docker-compose.yaml, test.sh, grade.py, task.json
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

## Check the export

Run Harbor's `oracle` agent and its `nop` agent on the export before any real
agent. `oracle` runs `solution/solve.sh`, which leaves the reference
deliverable where an agent leaves its own, so every task must score `reward`
1 with every [signal](#the-rewards) at 1; `nop` does nothing, so every task
must score `reward` 0. Anything else is a problem with the
export, the task or the host, which the trial's logs show (see
[Read the results](#read-the-results)).

```sh
harbor run -p harbor-gjson -a oracle -n 3 -o jobs --job-name oracle -y
harbor run -p harbor-gjson -a nop -n 3 -o jobs --job-name nop -y
```

`-p` takes the export or one task directory in it, `-n` is how many trials run
at once, and `-o` and `--job-name` say where the results go. `-y` answers yes
to Harbor's questions, such as whether it may read a variable from your
environment.

A `detect` task is graded by VulnGym's location match, which needs no key and
no network. To grade findings with the LLM judge instead, export with
`--detect-grader judge` and set the judge's key where Harbor runs, by default
an [OpenRouter](https://openrouter.ai) key for `google/gemini-3.8-flash`:

```sh
export SSEBENCH_JUDGE_API_KEY=<key>
```

Docker Compose, which Harbor runs with its environment, copies the key into
that task's verifier as a file only root can read, and into no other
container. It is on no command line and in no exported file. Without it, the
verifier cannot start: the trial records an error that names the variable,
after the agent has run. `--judge-model`, `--judge-base-url` and
`--judge-budget` choose another OpenAI-compatible judge at export time, and
`--line-tolerance` the location match's tolerance.

## Run an agent

```sh
harbor run -p harbor-gjson/<task directory> -a <agent> -m <model> -o jobs --job-name <name> -y
```

Harbor installs the agent at setup, as it does in any task: the agent's
container has the network then, so Harbor's installers for OpenCode, Claude
Code, Codex and the rest fetch what they need, and Terminus gets its tmux.
Once the agent's phase starts, the container reaches only the hosts that
Harbor adds for the agent's model, so the agent cannot fetch the project's
upstream or its fix. When the phase ends, Harbor gives the container the setup's
network again until it stops it. The task's first collect hook ends every
process the agent left and the check that may still run in the grader, which
shares that network, once Harbor has handled the agent's logs: a
fraction of a second after the phase with Docker in our tests, and longer
if the agent leaves many or large logs. The verifier has no network,
except a judged `detect` task's, which reaches the judge's host (see
[How a task runs](#how-a-task-runs)).

For example, OpenCode at a pinned version, with a model on OpenRouter:

```sh
harbor run -p harbor-gjson/<task directory> -a opencode --ak version=1.19.6 \
  -m openrouter/<model> -o jobs --job-name opencode -y
```

Harbor gives OpenCode, Claude Code and Codex the task's MCP server, so they
can call `test_patch`, `test_exploit` and `check_finding`, though a model may
not call them unless told to. Terminus has no MCP client: it reads the tools
only as text in its prompt.

### Keep the model's key off the command line

Harbor hands a container its variables on the command line: it runs
`docker compose exec -e NAME=VALUE`, so while the agent runs, its model key
is in the arguments of the `docker compose` and `docker` processes, which
every user of the host can read with `ps`. On a host you share, keep the key
out of Harbor's environment and give it to the agent in a file instead. For
OpenCode, write its provider settings to a file in a directory only you can
open (with an editor, so the key appears in no command line either):

```sh
mkdir -m 700 ~/opencode-key
$EDITOR ~/opencode-key/opencode.json
chmod 444 ~/opencode-key/opencode.json
```

```json
{ "provider": { "openrouter": { "options": { "apiKey": "<key>" } } } }
```

Then mount the file and name it in `OPENCODE_CONFIG`, which OpenCode merges
into the configuration Harbor writes. `--skip-credential-checks` lets Harbor
start without the key in its environment. Unset `OPENAI_API_KEY` too: when
it finds no OpenRouter key, Harbor passes that variable's value to OpenCode
as `OPENROUTER_API_KEY`, on the command line:

```sh
unset OPENROUTER_API_KEY OPENAI_API_KEY
harbor run -p harbor-gjson/<task directory> -a opencode --ak version=1.19.6 -m openrouter/<model> \
  -o jobs --job-name opencode -y --skip-credential-checks \
  --ae OPENCODE_CONFIG=/etc/opencode/key.json \
  --mounts-json '[{"type":"bind","source":"'"$HOME"'/opencode-key/opencode.json","target":"/etc/opencode/key.json","read_only":true}]'
```

The mount applies to the agent's container only. The agent can read the key
either way, as it can its environment in any Harbor trial.

## Read the results

Harbor prints each job's mean reward when it ends, and writes it all under
`-o`:

```text
jobs/<job name>/
├── result.json                   # the job: trials, errors, mean reward, rewards by trial
└── <task directory>__<suffix>/   # one per trial
    ├── result.json               # verifier_result.rewards and exception_info
    ├── trial.log
    ├── agent/                    # the agent's logs; trajectory.json for most agents
    ├── artifacts/var/lib/ssebench/capture/   # the deliverable the grader captured
    └── verifier/
        ├── reward.json           # the rewards: see below
        ├── ssebench-entrypoint.log
        └── ssebench/             # SSEBench's result.json, logs and graded source
```

A trial with rewards was graded (see [the rewards](#the-rewards)). A trial
without them has an `exception_info` that says why: setup, the agent, or grading failed,
and `verifier/ssebench/result.json` and the logs beside it show what SSEBench
saw. Trials below hint level 5 carry opaque names; `export.json` maps them
to tasks, kinds and hint levels. This lists each trial's task, kind, hint
level, reward and error:

```sh
for f in jobs/<job name>/*/result.json; do
  jq -r --slurpfile x harbor-gjson/export.json '.task_name as $n
    | ($x[0].tasks[] | select(.dir == $n)) as $t
    | [$t.task, $t.kind, $t.hint_level, (.verifier_result.rewards.reward // "-"),
       (.exception_info.exception_type // "")] | @tsv' "$f"
done
```

`harbor view jobs` serves a web page that browses the jobs, their trials and
the agents' trajectories.

### The rewards

The verifier writes `verifier/reward.json`, which Harbor reads into
`verifier_result.rewards`. Every value is a number from 0 to 1. `reward` is
always there; it is the headline that Harbor's viewer, job summary and other
tools show. The other keys are named signals of the task's kind, which Harbor
shows and averages beside it:

| Kind | Key | Value |
|---|---|---|
| `repair` | `reward` | 1 when SSEBench passed the patch, else 0. Always the product of the three signals below that are present. |
| | `repair.build` | 1 when the patch applies and the project builds; 0 when it does not apply or the build fails. |
| | `repair.attack_blocked` | 1 when every proof of concept is blocked; 0 when one still triggers, or the build failed. Absent for a task without proofs of concept. |
| | `repair.intent_tests` | 1 when the project's own tests and the hidden tests of the fix both pass, counting only those the task has; 0 when one fails, or the build failed. Absent for a task with neither. |
| `exploit` | `reward` | 1 when the proof of concept triggers on the vulnerable build and its decoy and not on the patched build, else 0. No other key. |
| `detect` (location match) | `reward` | The F1 score: the harmonic mean of the two keys below, 0 when both are 0, so it can lie between 0 and 1. |
| | `detection.precision` | The share of the finding's paths that matched a reference path. |
| | `detection.recall` | The share of the reference's paths that a path of the finding matched. |
| `detect` (judge) | `reward` | 1 when the judge passed the finding, else 0. No other key. |

Whether a repair task has proofs of concept or tests comes from its own
configuration, which the export copies into the verifier, so a signal that
is 0 because the build failed is never confused with one that the task does
not have.

`reward` is 0 or 1 for `repair`, `exploit` and a judged `detect`, and is the
pass or fail that SSEBench gives. For a `detect` task graded by the location
match it is continuous: a finding may name several paths, matched one-to-one
with the reference's (see [the location match](/concepts/grading#the-location-match)).
A finding with one path, against a reference with one path, scores 1 or 0,
as before findings had several paths. SSEBench's own `detect_result` still
says `passed` when F1 is above 0, but the Harbor reward is F1, not that
status. A missing, invalid or unscored finding scores 0 on all three.

A trial that SSEBench could not grade gets no `reward.json`, and Harbor
records a verifier error.

For example, a repair whose patch builds and blocks the attack but breaks a
test, and a detect finding with two paths, one of them right, against a
one-path reference:

```json
{"reward": 0.0, "repair.build": 1.0, "repair.attack_blocked": 1.0, "repair.intent_tests": 0.0}
```

```json
{"reward": 0.6666666666666666, "detection.precision": 0.5, "detection.recall": 1.0}
```

### Weight the signals

Harbor's built-in `mean`, `sum`, `min` and `max` count a key that a trial
lacks as 0, so a job that mixes kinds, or repair tasks with and without
tests, lowers every signal. Harbor also runs a metric script of your own:
[`tools/harbor/weighted_metric.py`](https://github.com/42-b3yond-6ug/ssebench/blob/main/tools/harbor/weighted_metric.py)
is an example. It skips the keys a trial lacks, averages each signal over the
trials that have it, and scores each trial by a weighted mean of its
signals; edit its `WEIGHTS` to suit an experiment. Name it in a job config:

```yaml
# job.yaml
metrics:
  - type: uv-script
    kwargs:
      script_path: tools/harbor/weighted_metric.py
```

```sh
harbor run -c job.yaml -p harbor-gjson -a oracle -o jobs --job-name weighted -y
```

Harbor runs it with `uv run` on a file of every trial's rewards and reports
what it returns: `reward`, `weighted`, a mean per signal, `trials` and
`ungraded`. An ungraded trial counts as 0 in `reward` and `weighted`, as
Harbor counts it.

## Clean up

Harbor removes each trial's containers, networks, volumes and images when
the trial ends; it keeps the image of its egress sidecar,
`harbor-prebuilt:harbor-docker-egress-control-sidecar--<hash>`. The tool and
case images of the exported tasks stay, for the next run; `export.json` names each task's tool image, and `docker rmi`
removes it and the case image, `<registry>/case/<dataset>/<task>`. BuildKit
keeps the cache of every build after its image is gone: see
`docker buildx du`.

## Troubleshooting

- **`all predefined address pools have been fully subnetted`.** Each running
  trial has a Docker network of its own, and Docker's default address pools
  hold about 30. Run fewer trials at once (`-n`), or give Docker larger pools
  with `default-address-pools` in its `daemon.json`.
- **The disk fills up.** A verifier builds the project from scratch, so a
  large project can write several GB per trial: 7 GB each for a Go project
  of about a million lines. Lower `-n` for such tasks.
- **`network_mode='allowlist' is not supported by EnvironmentType.DOCKER
  environment`.** Harbor checks that Docker can enforce a trial's network
  policy with a container that has 30 seconds to run, so on a busy host the
  check can fail although Docker can. Harbor then stops the whole job, and
  the trials it had started end without a result. Run the job again, with
  fewer trials at once if it recurs.

## How a task runs

Each trial runs three containers, all from the task's SSEBench tool image:

- **main**, the agent's: the tool image without what SSEBench keeps root-only
  (the task's config, scripts, reference patch, hidden tests, proofs of
  concept, reports and hints, and the pristine source), without the daemon,
  the evaluator and the entrypoint, and without the OpenCode that SSEBench's
  own runs use, so Harbor installs the agent it runs. The agent runs as the unprivileged
  `model` user. In a Java task it gets the Gradle home that the entrypoint
  gives it in an SSEBench run: `GRADLE_USER_HOME` is `/home/model/.gradle`,
  and the image's shared Gradle cache is the read-only dependency cache
  (`GRADLE_RO_DEP_CACHE`).
- **grader**, beside it: the entrypoint in `harbor` mode runs the daemon and
  the MCP server, which give the agent its check tools (`test_patch`,
  `test_exploit`, `check_finding`) as an SSEBench run does, gated by the
  export's [difficulty level](/concepts/difficulty-levels). The agent's
  source tree and archive are volumes the two containers share; the grader
  shares the agent's network namespace, so its tools obey the agent's
  network policy.
- **verifier**, after both have stopped: a fresh container that grades.
  Unless it runs the judge, it is alone on an internal Docker network of
  its own: it has an address other than loopback, as in an SSEBench run
  container, which a proof of concept or a test may need to act as a client
  on another host, and no route to any other container, to the host or out
  of it. The host gets no address on that network (Docker's `isolated`
  gateway mode, Docker 28 or newer).

When the agent has finished, a collect hook ends what still runs in main and
has the grader end the agent phase, which ends a check that still runs there.
Harbor then stops main, and a second hook asks the grader to capture the
deliverable, as the SSEBench evaluator reads it. Harbor hands the capture to the verifier, which replays it
through SSEBench's entrypoint and evaluator on a pristine tree, offline:

| Kind | Deliverable | Graded as in SSEBench |
|---|---|---|
| `repair` | the agent's diff against the task's base commit | build, proofs of concept, the project's tests and the hidden tests, on a pristine copy with the diff applied |
| `exploit` | `/tmp/sse-archive/exploit/<name>` | the run script's verdict on the vulnerable build, a random decoy and the patched build |
| `detect` | `/tmp/sse-archive/finding.json` | the export's [grader](/concepts/grading#grading-a-finding) against the reference finding: the location match, offline, or the judge, with the same rubric and threshold, whose host is the only one the verifier reaches |

The grade becomes [the rewards](#the-rewards). A trial that SSEBench could
not grade, such as a build that timed out, gets no reward: Harbor records a
verifier error. The verifier keeps SSEBench's `result.json` and logs in the
trial's `verifier/ssebench/`.

## Differences from SSEBench runs

- **Agents come from Harbor.** Their prompts, tools and harnesses differ from
  SSEBench's agents, so their scores are not comparable with SSEBench runs.
- **Grading runs twice as long.** The verifier builds the project again from
  scratch, as SSEBench's evaluator does, after the agent's container is gone.
  `--verifier-timeout` (default two hours) must cover that build and every
  check. In a container short of resources a check can exceed its
  [time limit](/concepts/grading#time-limit) and fail: Wireshark's pilot task ran past two hours with `--cpus 16
  --memory-mb 32768` and graded in 11 minutes with `--cpus 32 --memory-mb
  65536`.
- **`GOMAXPROCS` follows `--cpus` in the grader and the verifier only.**
  Their entrypoint sets it to the CPU limit, as in SSEBench runs. The agent's
  container starts without the entrypoint, so Go before 1.25 there sizes
  itself by the host's cores.
- **The network is Harbor's.** Harbor's egress policy replaces SSEBench's
  internal network and LiteLLM proxy; the agent calls its model directly.
  Harbor refuses a task whose policy its environment cannot enforce, such as
  Docker on a kernel without nftables, and its check can fail on a busy
  Docker host (see [Troubleshooting](#troubleshooting)). The export was
  tested with Harbor's Docker environment.
- **Setup has the network.** An SSEBench run container does not reach the
  internet unless the run opts in (`--egress open`). The agent's container
  in a Harbor trial does while Harbor installs the agent, and again from the
  end of the agent's phase until Harbor stops the container. A collect hook
  ends what the agent left running early in that second window, but until
  then it can reach the internet: while Harbor handles the agent's logs, a
  fraction of a second with Docker in our tests. An agent that fills its log
  folder makes that longer.
- **Names resolve in the agent's container.** Harbor's Docker egress control
  filters connections, not DNS: the agent can look up any name, though it
  cannot connect to it, so it could trade data with a DNS server of its own.
  The grader sets its name service to `/etc/hosts` only, so, as in an
  SSEBench run container, the system's name lookups find no outside name
  there and a project's network tests skip as they do in SSEBench; a program
  that sends its own DNS queries still gets answers.
- **The agent's check tools meet Harbor's proxy.** Harbor's egress proxy
  accepts every outgoing TCP connection before it drops it, and listens on
  port 12345 on every address, in the network namespace of the agent and the
  grader. A project test that expects a connection to fail or hang, such as
  some of Open Policy Agent's or a dial-timeout test that dials an unroutable
  address, therefore fails when the agent's `test_patch` runs it, and passes
  in the verifier, which has no network. The grader cannot leave that
  namespace: it serves the agent's tools on localhost, and Docker's default
  seccomp profile lets no container make a network namespace of its own.
- **Some protection is Harbor's.** The trial's files on the host and its
  artifacts are Harbor's to keep; SSEBench's [integrity model](/concepts/integrity) covers what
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
