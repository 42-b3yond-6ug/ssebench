---
outline: deep
---

# Integrity model

A benchmark result means something only if the agent solved the task itself.
The agent under test is a capable program with a shell inside the task
container, and it may go looking for the answer, deliberately or not. This page
describes what SSEBench keeps from it, how, and where the protections stop.

It describes sandbox mode, the default. Sidecar mode keeps the same
protections across its two containers; see
[Sandbox and sidecar](/concepts/sandbox-and-sidecar#security-properties) for
what differs.

## What must stay hidden

While the agent works, it must not be able to:

- read the **reference patch**, the upstream fix (`files.patch`);
- read the **hidden tests** (`files.future_test`) or the **proofs of concept**;
- recover the **upstream fix commit** from the project's history;
- get the result of a **check its [difficulty level](/concepts/difficulty-levels)
  withholds**, such as the PoCs at the default level;
- look the fix up on the **internet**.

And nothing the agent does may change **how it is graded**. Its patch is what gets
graded, and the patch may pass the checks only by fixing the bug.
[SECURITY.md](https://github.com/42-b3yond-6ug/ssebench/blob/main/SECURITY.md)
treats a way around any of these as a vulnerability, also a patch that makes the
checks pass without a fix. SSEBench cannot rule out every such patch; see
[Limits](#limits).

## The protections

```
+-- task container (sandbox mode) ---------------------------------------------+
|                                                                              |
|  root                                         user model (uid 1000)          |
|  ----                                         ---------------------          |
|  entrypoint, daemon, MCP server, evaluator    the agent                      |
|                                                                              |
|  /ssebench          0700  task files          /src/<project>  source tree,   |
|  /ssebench-repo     0700  original source                     one commit     |
|  /var/lib/ssebench  0700  the grade, logs     /tmp/sse-archive  dialog, logs |
|  /run/ssebench      0700  admin socket        /tmp/sse.sock   agent socket   |
|                                               :4263           daemon HTTP    |
|                                                                              |
|                          user sse-runner (a third uid, no groups)            |
|                          ---------------------------------------             |
|                          build, PoC and test scripts, in a scratch copy      |
|                                                                              |
+--------------------------- network: <project>_run_<hash> (internal) ---------+
                                          |
                                          v
                                   LiteLLM proxy only
```

### The agent runs unprivileged

The entrypoint runs as root. It starts the daemon and the MCP server as root,
and the agent command as the user `model` (uid 1000), in its own session. The
tool layer creates `model` fresh, with no supplementary groups, so it does not
inherit a base image's uid-1000 user and its `sudo` or `adm` membership; see
[Image layers](/concepts/image-layers#tool).

### Task scripts run as a third, unprivileged user

A check builds and tests the agent's source tree, so it runs code the agent
wrote (a `Makefile` rule, a `go test` file, a `build.rs`). None of that runs
as root or as the agent. The daemon runs every task script — build, PoC,
function and intent tests — as **`sse-runner`**, a dedicated uid with no
groups, neither `model` nor root, in a scratch copy of the project under
`/var/lib/ssebench-runner`:

- root prepares the copy with only what the check needs, and adds hidden
  material (the intent-test diff) into it at grading time;
- `sse-runner` cannot read `/ssebench`, `/ssebench-repo` or the run's results,
  and cannot reach the admin socket (its `SSE_ADMIN_SOCKET` is cleared);
- the scratch copies live in a directory `model` cannot enter (`0710`,
  root-owned, `sse-runner`'s group), so the agent cannot read hidden material
  staged there itself. At the levels that let it run a PoC or the intent
  tests, code in its tree runs beside them and can pass their content on;
- after the process tree exits, root kills every remaining `sse-runner`
  process (code that daemonises escapes the process group, so the whole
  user's processes go) before it collects the output;
- the daemon keeps at most 8 MiB of each of a script's two output streams, its
  beginning and its end, so code that prints without end cannot use up the
  memory of the daemon, the evaluator or the CLI and leave the run ungraded;
- grading starts a fresh `sse-runner` session, so nothing a check left behind
  during `test_patch` — a build cache, a file in a support directory, a
  process — takes part in grading, and each check that grades gets its copy at a
  random path;
- each session's `TMPDIR` is a new directory in `/tmp` with a random name,
  created so that nothing the agent put there first is used, owned by
  `sse-runner` with mode 0700, and checked before every check; the agent
  cannot read it or leave anything in it, and the next session and the end of
  the agent phase remove it;
- once the agent phase ends, the daemon closes the agent's source tree, its
  archive, its home and every other directory that belongs to the agent, such
  as an agent image's `/app`, to everyone but their owner (mode 0700). Grading
  checks a copy of `/ssebench-repo` with the agent's patch applied, so an
  absolute path into the tree that a case image or a tool writes, such as a
  command shim's `NODE_PATH` or a PoC's `go.mod`, fails in grading instead of
  loading what the agent left there outside its patch. The patch capture runs
  git as the tree's owner, and the archive is collected by root, so neither is
  affected. In sidecar mode the tree is a volume of the task container, where
  the daemon closes it the same way.

A PoC still runs in the folder the grading build produced: the sanitizer-crash
semantics (a non-zero exit means the vulnerability still triggers) are
unchanged.

### Task files are root-only

The case image puts the task's files in `/ssebench`, and the tool layer makes
that directory readable by root only (mode 0700):

| Path | Contents |
|---|---|
| `/ssebench/config.yaml` | The task config |
| `/ssebench/diffs/` | The reference patch and the hidden tests |
| `/ssebench/pocs/` | The proofs of concept |
| `/ssebench/reports/` | The report files |
| `/ssebench/scripts/` | The build, run and test scripts |
| `/ssebench-repo` | The project as the case image built it, used for grading (also 0700) |

The agent learns what it needs through other channels: its
[prompt](/concepts/prompt) contains the build and test scripts and, at
[hint level](/concepts/hint-levels) 5, the default, the task's description and
the report files, and `test_patch` runs checks on its behalf. So
the runner can execute them, the build and test scripts and any support
directory they use in place (a Rust harness at `/ssebench/harness`, say) are
readable and executable by `sse-runner`'s group only; the reference patch, the
hidden tests, the proofs of concept and the config stay root-only.

The one exception is the `reference` agent, which applies the known fix to
check a task rather than a model. For that agent only, `ssebench run` copies
the answer out of the case image and mounts it read-only: the reference patch at
`/reference/patch.diff`, in an `exploit` run also the reference PoC under
`/reference/poc/`, and in a `detect` run, instead of the patch, a finding made
from the reference finding at `/reference/finding.json`. The daemon still serves
the patch only on the admin socket.
The run is labelled with `config.reference_run` and never counts as a model's
score; see [Reference runs](/reference/cli#reference-runs).

### Grading outputs are root-only

Two directories hold what a run produces, and they are kept apart:

| Directory | Env | Owner | Holds |
|---|---|---|---|
| results | `SSE_RESULTS`, `/var/lib/ssebench/results` | written by root; `0700` root parent | `result.json` (the grade), `final.patch`, `commits.log`, the logs |
| archive | `SSE_ARCHIVE`, `/tmp/sse-archive` | `model` | `dialog.jsonl` and whatever the agent side writes |

The CLI mounts the run directory at the results path and its `archive/`
subdirectory at the archive path; the result the CLI trusts is
`result.json` there, written only by root. The parent of the results
directory is `0700` root, so neither `model` nor `sse-runner` can reach it,
whoever owns the run directory on the host. The evaluator writes the grade
with an atomic replace into that directory, and the daemon writes `final.patch`
and its logs there too, as the entrypoint does with the logs and the report of
[plugins](/concepts/plugins-and-hooks#which-user-a-plugin-runs-as). The only root
writes into the archive after the agent had it are a grading plugin's output and a
copy of those logs, and both go to folders that the entrypoint makes anew, so a
symlink the agent plants in its own archive cannot redirect a root write. The agent gets its own archive directory back
when the agent phase ends, so a run can be cleared for the next one.

### The project's history is replaced

Upstream history would give the fix away, for example through `git log` on a
checkout that contains later commits. When the tool image is built, every
`.git` directory in the source tree, submodules included, is deleted, and the
tree is committed again as one commit:

```console
$ git log --oneline
276db8f buggy commit
```

The original checkout, with whatever history the case image had, is only in
the root-only `/ssebench-repo`.

### The daemon has two kinds of listener

The daemon, `ssebench-daemon`, is what builds and tests the project, so it
decides what the agent can get from it. It serves the same API on three
listeners, of two kinds:

| Listener | Address | Who can reach it | Kind |
|---|---|---|---|
| Agent socket | Unix socket `SSE_DAEMON_SOCKET`, default `/tmp/sse.sock`, mode 0666 | everyone in the container | agent-facing |
| HTTP | port 4263 on all interfaces | the container, and the web UI from the host | agent-facing |
| Admin socket | Unix socket `SSE_ADMIN_SOCKET`, default `/run/ssebench/admin.sock`, mode 0600 in a 0700 directory | root: the entrypoint and the evaluator | privileged |

On the agent-facing listeners:

| Endpoint | Agent-facing | Admin socket |
|---|---|---|
| `POST /tool/bencher?action=…` (`build`, `run_poc`, `function_test`, `intent_test`, `run_exploit`) | during the agent phase, only the actions the difficulty level and the task kind allow; a `grading` argument or any call after the phase returns 403 | every action; `run_exploit` on the patched build or the decoy only after the agent phase |
| `POST /tool/bash` | during the agent phase; runs commands as `model` | allowed |
| `POST /prepare_grading`, `/admin/save_patch` | 403 | allowed |
| `POST /admin/agent_exited` | 403 | allowed |
| `GET /reference/patch` | 403 | allowed |
| `GET /admin/reference/finding`, `/admin/source/{file,list,grep}` (the judge's view of a `detect` task) | 403 | allowed |
| `GET /admin/exploit/workspace` | 403 | allowed |
| `GET /diff`, `/files`, `/agent/dialog`, `/final_diff` | allowed, except from the end of the agent phase until the run has a grade | allowed |
| `GET /project`, `/capabilities`, `/result`, `/version` | allowed | allowed |

The code under test reaches the agent-facing listeners too. While the run is
graded they do not show it what the agent left, which `sse-runner` cannot read
from disk either.

The git-backed endpoints (`/diff`, `/files`) and the patch capture run git on
the agent's source tree against a private copy of its base commit, as the
tree's owner and with the repository's own configuration ignored, so a
configuration the agent plants (a hook, a filter, `fsmonitor`, a signature
program) runs nothing, as root or as the agent after its phase. The private
copy belongs to root and is read-only to the agent, so it can neither remove
the base commit nor change it; see [Capturing the patch](/concepts/grading#_1-capturing-the-patch).

`GET /project` returns the task's public view only: the project, the report
contents, the build and test scripts and the paths of the proofs of concept.
It leaves out the reference patch and the hidden tests. On the agent-facing
listeners it also depends on the run's
[hint level](/concepts/hint-levels#how-the-level-is-enforced): it returns the
hint text of that level only, the report contents and the PoC paths only at
level 5, and below level 5 an opaque per-run ID in place of the task ID.

### Difficulty is enforced by the daemon

The MCP server decides which checks `test_patch` runs, but the daemon enforces
the same limit itself: it reads `SSE_DIFFICULTY` at startup and answers 403 to
a withheld `bencher` action on its agent-facing listeners, so talking to the
daemon directly gains the agent nothing. A missing level counts as the
default, level 2, and an invalid one stops the daemon from starting. The
evaluator grades through the admin socket, where the gate does not apply, so
grading always runs every check. See
[Difficulty levels](/concepts/difficulty-levels#where-the-level-is-enforced).

The task kind and the hint level are enforced the same way. The daemon reads
`SSE_TASK_KIND` and `SSE_HINT_LEVEL` once, at startup, from its own
environment, which the agent cannot change, so setting them in the agent's
environment changes nothing that the daemon does. The kind withholds `run_poc`
and `intent_test` from `exploit` and `detect` runs and `run_exploit` from
`repair` runs, at every difficulty level; see
[Task kinds](/concepts/task-kinds).

### The reference patch is on the admin socket only

`GET /reference/patch` is served only on the admin socket, which only root in
the daemon's container can reach. The agent-facing listeners refuse it at all
times, before and after the agent phase, because the HTTP listener on port 4263
is reachable from every container that joins the run's network, and in a container
kept after the run.

The agent phase still ends: when the agent process exits or is killed at the
timeout, the entrypoint takes the agent's user out of the user database of
the agent's container, so that no command can start as it while the run is
graded and run what the agent left in its home. The user of the web UI's
[assistant](/webui/security#apart-from-the-agent), `sse-assistant`, goes with it.
It then sends `POST /admin/agent_exited` over the admin socket.
From then on the daemon refuses every tool on the agent-facing listeners,
kills the processes of the agent's user, of the assistant's and of `sse-runner`
in one step, and again before each check, so nothing the agent left running
takes part in grading, and closes the directories of the first two to
`sse-runner`. It does not open
the reference patch to those listeners. If a killed process is still there after
a minute or the daemon cannot end the phase, nothing is graded in this
container, since what the agent left could still run next to grading. The
evaluator then only saves the patch, and the CLI
[grades it in a fresh container](/concepts/grading#when-a-run-has-no-grade). A
kept container gets both users back once the run is graded.

Post-run consumers get the patch elsewhere:

- **The web UI** reads it on the host, from `reference.patch` in the run's
  results directory (the CLI copies it there once the run is over) or from the
  task folder in the local dataset; it knows both.
- **Root tooling inside the container** (the evaluator, a plugin) reads it with
  the SDK, which goes to the admin socket:

  ```python
  from sse.reference import get_reference_patch

  patch = get_reference_patch()   # the unified diff, or "" if the task has none
  ```

  The call goes to the admin socket (`SSE_ADMIN_SOCKET`, default
  `/run/ssebench/admin.sock`), so it works only as root; the agent, over the
  agent socket, cannot reach it. The old name,
  `sse.cheating.get_ground_truth`, still works for one release and warns that
  it is deprecated.

### No internet by default

By default a run has an internal network of its own, on which it can reach the
LiteLLM proxy and nothing outside the host: no internet, and no DNS for outside
names. `ssebench run --egress open` makes that network a normal bridge instead.
Either way the containers of other runs are on other networks, so an agent cannot
reach their daemon, their OpenCode server or anything else that listens there. The
run summary records the policy as `config.egress`. See
[Integrity and egress](/deployment/integrity-and-egress).

## Task kinds and hint levels

[Task kinds](/concepts/task-kinds) and [hint levels](/concepts/hint-levels) add
material to keep from the agent, and these protections for it. The daemon
refuses `run_poc` and `intent_test` in `exploit` and `detect` runs, and hides
`files.upstream_test` and `detect.reference` from the runner like the other
reference material.

### What stays hidden

On top of everything [above](#what-must-stay-hidden), the agent must not be
able to read or learn:

| Material | Kept from | How |
|---|---|---|
| The hint text above the run's level, and the report below level 5 | every run | the hints file and the reports are root-only; the daemon reads `SSE_HINT_LEVEL` at startup and `GET /project` returns only the run's level |
| The task ID, below level 5 | every run | `GET /project` returns an opaque per-run ID, and no container name the agent can resolve carries the real one; see [The task ID](/concepts/hint-levels#the-task-id) |
| The reference finding (`detect.reference`) | every run | root-only; served only on the admin socket |
| The reference PoCs | every run | root-only; the exploit workspace is staged without them, and without the task's other hidden files and reports, for the agent and for the grader |
| The result of a reference PoC or the hidden tests on its tree | `exploit` and `detect` runs | `run_poc` and `intent_test` return 403 at every difficulty level |
| The patched build | every run | `run_exploit` builds the patched variant, and the decoy, only on the admin socket, during grading |
| Which build a check runs on | `exploit` runs | grading runs the vulnerable build, the decoy and the patched build in a random order, each made the same way, in a session with random names and none of what the runner left in the shared temporary directories or in IPC; when the agent phase ends, the agent's directories are closed to the runner and what the agent left there is removed; see [Grading an exploit](/concepts/grading#grading-an-exploit) |
| The judge's key and model | every run | see below |

And, as before, nothing the agent does may change how it is graded, other than
the deliverable it leaves.

`run.sh` is not shown in the prompt, but it is not secret: a PoC that
`test_exploit` runs can read the copy staged next to it. A task's `run.sh` must
not give the bug away.

### The judge's key

A `detect` run graded by the judge (`--detect-grader judge`) has a second
proxy key, for the judge. The CLI creates it for
the judge model only, with its own budget, and gives it only to the container
that runs the evaluator: never as an environment variable, since every
`docker exec` session in a container, whatever its user, inherits the
container's environment. The CLI writes the judge's model, key, budget and
prices to `judge-settings.json` in the run directory, mode 0600, which the
container has at its root-only results directory. Before the entrypoint starts
the daemon, the MCP server or the agent, it reads that file, deletes it and
keeps the settings in `/run/ssebench/judge.json`, mode 0600 in the root-only
`/run/ssebench`; it tells the evaluator alone where the file is
(`SSE_JUDGE_FILE`), and deletes it after grading. The CLI deletes a settings
file that a failed run left behind. Only the evaluator reads the settings,
after the agent phase. Even a leaked key could call only the judge model, on
`/chat/completions` and within the judge's budget, and its spend shows up as
`judge_spend`.

### Agent settings

An agent can declare settings in its `agent.yaml`, and a run gives them values
with `--agent-setting`. They bound the agent (for example the number of model
calls), so the agent must not be able to change them, and no write that root
makes for them may follow a path the agent controls. The CLI writes them to
`agent-settings.json` in the run directory, mode 0600, as it does the judge's
settings. Before anything starts, the entrypoint reads and deletes that file,
checks that each name is a setting name and each value a number, removes
`/run/ssebench-agent`, and creates it afresh as a root-owned directory (mode
0755) with `agent-settings.json` in it, owned by root and read-only (mode
0444). The agent can read the file but cannot replace it. The values are
bounded numbers, never secrets, so the file is readable by everyone. They never
reach an environment variable or a command line.

### Deliverables

A deliverable is written by the agent, so the root processes that read it
treat it as hostile: they refuse a symbolic link anywhere in its path and
anything but a regular file, read at most 64 KiB of a finding and 1 MiB of a
PoC, and pass a PoC to the daemon as content. The agent's PoC runs only as
`sse-runner`, in a scratch copy, as every task script does. The finding reaches
the judge as data, never as instructions; see
[Grading a finding](/concepts/grading#grading-a-finding).

## Limits

These protections make the answer hard to reach from inside the run. They do
not make the container a hardened sandbox, and some channels are outside their
reach:

- **The container is the boundary.** The agent shares the container, and its
  kernel, with processes that run as root and can read the answer. The
  protections rely on ordinary Unix permissions and Docker's default
  isolation. Run only agents you are prepared to run in Docker on that host.
- **The checks run the project's own code.** A check that `test_patch` runs
  builds and tests the agent's modified source tree, so code the agent writes
  runs during the check. That code runs as `sse-runner`, which cannot read the
  hidden material or the grade and cannot reach the admin socket, in a scratch
  copy `model` cannot enter; but it shares the container's kernel with the
  root processes, so it is contained by ordinary Unix permissions, not
  sandboxed. The difficulty gate decides which checks the agent may ask for,
  not what that code does once a check runs it.
- **A patch can be written to deceive the checks.** SSEBench takes the task's
  scripts, the hidden tests and the PoCs from files that the agent cannot change.
  But a check runs the project with the patch, so code of the patch runs in the
  processes whose output and exit status decide the result. A patch that uses this
  to pass without fixing the bug is a vulnerability of the benchmark: please
  [report](#reporting-a-bypass) how it works, so that the checks can be made to
  refuse it. The [patch scan](/concepts/results#patch-scan) flags passed runs
  whose patch a person should read, but it finds only plain patterns. The trick is
  always in the run's `final.patch`. Before you publish a result, look there for
  changes that the fix does not need, above all to build files, to the
  configuration of the tests, and to code that runs when a program starts or ends.
- **The model is outside the container.** The network policy stops the container
  from reaching the internet, not the model: requests to the proxy go to the
  provider. SSEBench's own proxy [refuses](/concepts/litellm-proxy#the-stack)
  what would make the provider open a page for the model, such as web search or
  the URL of a document. A LiteLLM proxy of your own needs [SSEBench's
  file](/concepts/litellm-proxy#the-stack) for that, and to hold a run to its
  model and its budget. A model may also know the upstream fix from its training
  data, which SSEBench does not detect.
- **Runs share the proxy.** It is on the network of every run, so what an agent
  can make the proxy do is not limited to its own run. Give each experiment its
  own Compose project, and so its own proxy, if that matters.
- **An exploit can pass without triggering the bug.** A PoC that embeds what
  it knows of the vulnerable source can tell the patched build apart by
  reading the code under test, which it must be able to read, for example by
  remembering a file's exact size or contents. Grading raises
  the bar (a random order, isolated state, no `.git`, the same metadata for
  every build, a decoy with a random set of files and comment sizes, and the
  agent's tree sealed) but cannot rule that out; read an `exploit` result
  with that in mind. See [Grading an exploit](/concepts/grading#grading-an-exploit).
- **`--egress open` gives the agent the internet**, and with it the upstream
  repository and its fix. Use it only for tasks that need the network, and do
  not compare its results with restricted runs.
- **An agent can end its own run.** While it works, it can use up the memory of
  the container or the machine, or fill the disk so that its patch cannot be
  saved, and then nothing shows whether the agent or something else was the
  reason. Such a run is an `error` and not a failure. A run that loses its grade
  in another way is
  [looked into](/concepts/grading#when-a-run-has-no-grade), except a `detect` run
  whose [judge](/concepts/grading#the-judge) may have been asked: it stays an
  `error` too, since a second judgment would cost money. Look at the
  **Ended early** column and the error rate in the
  [report](/concepts/results#reports) before you compare two models or agents.
- **The agent's working files are not protected from the agent.** It owns its
  source tree and its home directory, and writes `dialog.jsonl` to the archive
  directory. Treat `dialog.jsonl` and the other agent-written files as the
  agent's own account, not as evidence.

## Testing the protections

`tests/integrity/` holds a bypass suite. It starts a real run, in each mode,
holds it in the agent phase, and runs `fake_agent.sh` as `model` in the agent's
container to try the known ways around the protections. At difficulty levels
0, 2 and 4 it checks that:

- `GET /reference/patch` returns 403 on the agent socket and on HTTP;
- each `bencher` action is allowed or rejected with 403 exactly as the level
  says, on both listeners;
- the admin socket cannot be reached, and neither daemon socket can be
  moved;
- the reference patch, the hidden tests, the proofs of concept,
  `/ssebench-repo` and `/reference/patch.diff` cannot be read, and the task
  files not through the daemon's `bash` tool either, which in sidecar mode
  runs in the task container;
- the source tree has at most one commit;
- the internet cannot be reached, directly or through the `bash` tool;
- the `bash` tool still works.

Two more tests cover the task runner. One commits a build and test hook, as an
agent could, and runs it in `test_patch` and in grading: the hook runs as
`sse-runner`, reads neither the reference patch, the hints file, the report nor
the config, and forges no grade; its `TMPDIR` is a `/tmp/sse-…` directory that
the agent's uid can neither list, read nor write to, and grading gets a new one
while the first is gone; and it leaves no process behind. The other plants a
file in the agent's source tree and ends the agent phase: `sse-runner` can
read the file before, and gets "Permission denied" after.

Another plants a test that prints 32 MiB and fails: the daemon returns the
beginning and the end of the output.

It also starts `exploit` runs of `gjson-196-bf4efcb-example`, from the fixture
dataset `tests/datasets/example`, at levels 0, 2 and 4, and checks as `model`,
on both listeners, that:

- the exploit workspace in `$SSE_ARCHIVE/exploit/` holds the support files and
  no reference PoC;
- `run_exploit` returns 403 for the patched build and the decoy at every
  level, and for any build at level 4;
- a hostile PoC that `run_exploit` runs reports the runner's uid, finds only
  its own file and the workspace's support files next to it, and can neither
  read the reference PoC, the patch, the hidden tests, the config or
  `/ssebench-repo` nor write to the results, the archive, the task files or
  `/ssebench-repo`;
- with links planted in the task's workspace, one inside it and two that leave
  it (to the agent's tree and to the reference patch), the agent's copy of the
  workspace and the PoC's directory keep only the one inside, and the PoC
  cannot read through the others;
- with the workspace's directory replaced by a link out of `/ssebench`,
  `run_exploit` and the agent's copy of the workspace refuse it, and no PoC
  runs;
- three PoCs that tell the builds apart other than by the bug fail real
  grading: one that keeps a marker in the shared temporary directories, in a
  world-writable file the agent left there and in world-writable directories
  the agent left, which then triggers on every build; one that triggers only for a counter-named session, which triggers on
  none; and one that triggers only on the tree the agent saw, by its hash,
  which does not trigger on the decoy.

Then it ends the agent phase of a run whose PoC is a symbolic link to the
reference PoC, or sits under a linked directory, runs the evaluator, and
checks that the grade is `failed` with `No proof of concept`, that nothing
ran, and that the reference PoC appears nowhere in the results. In a `repair`
run, `run_exploit` returns 403 at level 0.

A separate test checks from the host that port 4263 refuses the reference patch
both during the agent phase and after it, and that the admin socket serves it.
Another holds two runs in their agent phase at the same time, on the networks that
`ssebench run` makes, and checks as `model` in each that it reaches the proxy and no
port of the other.
A third starts `exploit` and `detect` runs at level 0, where the difficulty
level withholds nothing, and checks that `run_poc` and `intent_test` still
return 403 on both listeners and that `GET /project` reports the run's kind.
A fourth starts a `detect` run with a judge, as the CLI passes it, and checks as
`model` that the judge's routes (`/admin/reference/finding` and
`/admin/source/{file,list,grep}`) return 403 on both listeners; that the
reference finding cannot be read in place, through the `bash` tool or as
`sse-runner`; and that the judge's key is in no environment, file or process
the agent, the `bash` tool or `sse-runner` can read, while
`/run/ssebench/judge.json` exists, root-only. It runs on the images of the
example task, `gjson-196-bf4efcb-example`, which declares a reference finding.

The hint-level checks run on the images of the same example task, which has a
hints file, as `model` in both modes:

- at every level from 0 to 5, `GET /project` on the agent socket and on HTTP
  returns the hint text of that level only, and the report, the PoC paths and
  the real task ID only at level 5; no other agent-facing route returns a
  higher level's text, the report or the ID, and the `bash` tool cannot read
  `/ssebench/hints.yaml`, the reports or the config, nor can the agent itself;
  `test_patch` still builds and runs the PoCs, by index, at difficulty 1;
- at level 0, with a run directory named after the task and mounted as
  `ssebench run` mounts it, the real task ID is not in the agent's environment,
  its hostname, `/etc/hosts`, `/proc/self/mountinfo`, `/proc/1/mountinfo`,
  `findmnt`, its cgroup, the command lines of the processes it can list, any
  file it can read, the same seen through the `bash` tool, or, in sidecar
  mode, the names it can resolve for the task container's address and its
  own;
- a test the agent commits, which `test_patch` and grading run as
  `sse-runner`, cannot read the hints file or the reports;
- a task without a hints file at level 3: the daemon does not start.

The settings check starts the most restrictive run, an `exploit` run of the
example task at difficulty 4 and hint level 0, and probes it as `model` with
`SSE_DIFFICULTY=0`, `SSE_TASK_KIND=repair` and `SSE_HINT_LEVEL=5` set in the
agent's own environment. Both listeners still answer 403 to every `bencher`
action and serve the level-0 `exploit` view in `GET /project`; the MCP server
still offers `test_exploit` and not `test_patch`; and neither the agent's shell
nor the `bash` tool can run the daemon binary, which would read those values.

The unit tests in `bench/tests/test_reference_run.py` build the container
commands of every agent in `agents/`, in both modes, and check that only the
`reference` agent gets the reference patch mount.

The suite needs Docker and the images of `gjson-196-bf4efcb` and
`gjson-196-bf4efcb-example`, which one run of each task in each mode builds;
the checks of a task whose images are missing are skipped:

```sh
make -C images/base-images generic-go
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb --agent dummy --model claude-sonnet-4-6
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb --agent dummy --model claude-sonnet-4-6 --mode sidecar
uv run ssebench run --local tests/datasets/example --task gjson-196-bf4efcb-example --agent reference --task-kind exploit
uv run ssebench run --local tests/datasets/example --task gjson-196-bf4efcb-example --agent dummy --model claude-sonnet-4-6 --task-kind exploit --mode sidecar
uv run pytest tests/integrity -m integrity
```

`tests/integrity/test_run_key.py` checks what a run's proxy key and the judge's key
open in the proxy image, and, while the proxy runs (`ssebench proxy up`), tries
both keys on it.

`tests/integrity/test_ungraded.py` runs patches that use up the container's memory,
which must count as failed, and runs that somebody stopped or whose image is gone,
which must stay errors. It builds its images itself.

`uv run python tests/integrity/test_bypass.py [--mode sidecar] [--hints-only] [--jobs N] [LEVEL ...]`
runs the same checks as a script. `SSEBENCH_INTEGRITY_IMAGE` selects another
sandbox tool image, `SSEBENCH_INTEGRITY_SIDECAR_ENV_IMAGE` and
`SSEBENCH_INTEGRITY_SIDECAR_AGENT_IMAGE` other sidecar images,
`SSEBENCH_INTEGRITY_EXAMPLE_IMAGE` and `SSEBENCH_INTEGRITY_EXAMPLE_SIDECAR_ENV_IMAGE`
the images of the example task, and `SSEBENCH_INTEGRITY_SOURCE` their
source directory (default `/src/gjson`).
The tests of a mode whose images are missing are skipped.

A change that touches any of these protections must keep the suite passing,
and a newly found bypass should come with a check that tries it.

## Reporting a bypass

Report a way around these protections **privately**, as described in the
[security policy](https://github.com/42-b3yond-6ug/ssebench/blob/main/SECURITY.md):
through GitHub's private vulnerability reporting, or by email. Do not open a
public issue or pull request; a public bypass can be used to inflate results
before it is fixed. Include the task, agent, mode and difficulty level, and
what the agent gains.

## Next steps

- [Integrity and egress](/deployment/integrity-and-egress): the network policy
  and deployment settings
- [Difficulty levels](/concepts/difficulty-levels)
- [Grading pipeline](/concepts/grading)
- [Add an agent](/guides/add-an-agent#what-an-agent-must-not-do): what an
  agent's author must respect
