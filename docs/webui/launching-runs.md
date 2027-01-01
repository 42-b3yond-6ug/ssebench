---
outline: deep
---

# Launching runs

The launch wizard starts runs from the browser. It collects a task, an agent, a
model, an execution mode and a few run options, then runs
`ssebench run --keep-container` once per task (as `uv run ssebench`, unless
`SSEBENCH_CLI` says otherwise), in the SSEBench checkout that the web UI serves. What a launched
run does is what [`ssebench run`](/reference/cli#ssebench-run) does, so
everything on that page applies.

To launch on the Docker backend, run the web UI from a checkout, as in `just
webui`. The [container image](/webui/#in-a-container) carries the models and the
agents but no local tasks. Launch from it only on the Kubernetes backend, where the
[Helm chart](/deployment/kubernetes#install-with-helm) runs it, with the tasks of
the catalog. A [hosted server](/webui/security#hosted-mode), which the chart
installs by default, refuses launches.

A launch runs on the runner backend that `SSEBENCH_BACKEND` names, like
`ssebench run` on the command line. A backend that cannot build images needs
`SSEBENCH_PREBUILT=1` in the server's environment; see [Runner
backends](/concepts/runner-backends#prebuilt-images).

## Before you launch

The wizard does not start anything that the command line would not. Have these
ready first:

- **`.env`** with the proxy secrets and the key of your model's provider.
  `just setup` writes the file; see [Local stack](/deployment/compose). The run
  starts the [LiteLLM proxy](/concepts/litellm-proxy) if it is not running.
- **Docker**, `uv` and the images the task needs. The first launch of a task
  builds its case image, which can take minutes; the launch output shows the
  build.
- **A model that works.** The wizard lists every model in `models/*.yaml` and
  warns about a model whose provider key `.env` does not set, using the checks of
  [`ssebench doctor`](/reference/cli#ssebench-doctor); it does not stop you. A
  model without a key fails when the agent first calls it. The `dummy` and
  `reference` agents make no model calls, so they need no key.

## The wizard

Click **Launch New Test** in the sidebar or on the home page, or press <kbd>N</kbd>. The **Launch**
tab of the dialog has seven steps, and a step needs a choice before **Next**
works. **Back**, the step tabs and the **Edit** links on the last step return to
an earlier step. The wizard starts from the agent, model and mode of your last
launch in this browser, and once every step before Review has an answer,
**Skip to review** goes straight there. The footer lists the choices made so
far, each a way back to its step. Hover a disabled **Next** to see what the step
still needs.

![The task step of the launch wizard, with a local task selected](/images/webui/launch-task.png)

### 1. Task

Pick one or more tasks from one of two sources:

| Tab | Lists | Set by |
|---|---|---|
| **Catalog** | The tasks of the [task catalog](/reference/cli#task-catalog), with their language | `SSEBENCH_CATALOG`, else the bundled pilot manifest |
| **Local** | The task folders of a dataset directory | `SSEBENCH_LOCAL_TASKS`, else `datasets/pilot` in the checkout |

A tab is disabled when its source has no tasks: **Catalog** shows `off` when no
catalog is configured, and `SSEBENCH_CATALOG` can be the path or URL of a
manifest, a dataset directory, or a catalog service. Both variables are listed
in [Environment variables](/reference/environment#web-ui).

A task is one vulnerability, so it has one row, which shows its language, the
[task kinds](/concepts/task-kinds) it declares (`repair`, `exploit`,
`detect`) and the [hint levels](/concepts/hint-levels) it supports, such as
`hints 0–5` for a task with a hints file and `hints 0, 5` for one without. The
kinds and levels are what a run can ask of the task; you choose them in the next
step. The search box filters by task ID, language, project or kind. The list shows the first 100 matches, and **Select
all** selects only those. Switching tabs clears the selection.

A catalog task runs like `ssebench run --catalog <location>`: its case image is
pulled from the registry, and built from the task folder if the pull fails. A
local task runs like `--local <directory>` and always builds its case image from
the folder.

### 2. Kind

What the runs ask of the selected tasks:

| Option | Choices | Default |
|---|---|---|
| Task kind | `repair`, `exploit` or `detect`, as in [Task kinds](/concepts/task-kinds); a kind that not every selected task declares is disabled | `repair` |
| Grader | `detect` only: the location match or the LLM judge, as `--detect-grader`; see [Grading a finding](/concepts/grading#grading-a-finding) | Location match |
| Judge model, judge budget | With the LLM judge only: a model from `models/` and a budget in US dollars, as `--judge-model` and `--judge-budget` | No model, so you have to choose one; 0.50 |
| Hint level | 0 to 5, as in [Hint levels](/concepts/hint-levels), for any kind; levels 1 to 4 only when every selected task has a hints file | 5, `REPORT` |

![The Kind step with detect chosen, hint level 2 and the judge's fields](/images/webui/launch-kind.png)

### 3. Agent

One card per directory under `agents/`: `claude-code`, `codex`, `dummy`,
`opencode`, `pi` and `reference` at the time of writing, and any agent you
[add](/guides/add-an-agent). The `reference` and `dummy` agents, which make no
model calls, are listed apart as control runs. The agent of your last launch is
selected first, else the first agent.

### 4. Model

The models of `models/*.yaml`, grouped by provider, each with its ID; the step
opens the provider of the selected model, else the first with a key set. The
model of your last launch is selected if it still exists; otherwise none is, and
you have to choose one. To add a model, see
[Add a model](/guides/add-a-model).

A provider whose key is not set in `.env` says `Key missing` on its header (a
model that needs a key of its own says so on its card),
and choosing it shows which variable to set. The proxy reads provider keys from
`.env` only, when it starts, so after adding a key restart it with
`ssebench proxy up`. The warning needs `uv run ssebench doctor --json` to work
in the checkout; without it the wizard shows no warnings.

The `reference` agent makes no model calls, so for it this step only says that no
model is needed, and the run's model is `none`.

### 5. Mode

**Sandbox** runs the agent and the SDK in one container. **Sidecar** runs them in
two, and is experimental; see [Sandbox and sidecar](/concepts/sandbox-and-sidecar).

### 6. Options

Each option starts at the default of [`ssebench run`](/reference/cli#ssebench-run).
Only a value you change is passed on, except the network egress, which is always
passed, so `SSEBENCH_EGRESS` does not apply to a launch from the wizard:

| Option | Choices | Default |
|---|---|---|
| Difficulty | 0 to 4, as in [Difficulty levels](/concepts/difficulty-levels); the step shows which checks `test_patch` runs at the chosen level | 2, `NO_FUTURE_TEST` |
| Timeout | Whole minutes, 1 to 10080 | 60 (`--timeout` takes seconds; the wizard converts) |
| Network egress | **Restricted** reaches the LiteLLM proxy but not the internet; **Open** also reaches the internet | Restricted; see [Integrity and egress](/deployment/integrity-and-egress) |
| Plugins | The plugins that `runtime/plugins/plugins.yaml` declares | The plugins that file enables |

Plugins run in sandbox mode only. Selecting plugins **replaces** the ones that
`plugins.yaml` enables for that run, as `--plugin` does, and a run cannot switch
off every plugin that the file enables.

When the agent declares settings in its `agent.yaml`, such as `PI_MAX_CALLS` of
the `pi` agent, and the runner backend can hand them to a run (`ssebench runs
list --json` says so in `supports_agent_settings`), the step has a field for each, which checks the setting's type
and bounds. An empty field leaves the setting unset; a value is passed as
`--agent-setting NAME=VALUE`.

The server asks the CLI once which of `--task-kind`, `--detect-grader`,
`--judge-model`, `--hint-level` and `--agent-setting` it takes (`ssebench run --help`), and the
wizard hides the options that it does not, so the wizard also works with an older
CLI in `SSEBENCH_CLI`.

### 7. Review

![The review step, with the command the launch corresponds to](/images/webui/launch-review.png)

The summary lists the choices, every option's value included, and the preview
shows the command each task corresponds to, with the network egress and the
options you changed. A
missing provider key shows right above the buttons; **Change model** then
leads, **Change judge** follows when the judge lacks its key, and the launch
button reads **Launch anyway**. The Judge row warns when the
judge comes from the same provider as the model under test. The button reads **Launch Task**,
or **Launch N Tasks** when you selected several.

Launching several tasks starts all their `ssebench run` processes at once, with
no limit. Each builds images and starts a container, so a large selection can
exhaust the host's CPU, memory or disk.

When a launch is refused, for example because its task no longer exists, the
wizard stays open, names the task and the reason, and keeps only the refused
tasks selected. The others have started. A task whose launch got no answer, for
example because the connection dropped, may have started too: the wizard says so
and deselects it. Check the sidebar before you launch it again.

Each launch has an ID, which the web UI passes to `ssebench run --run-id`, and
the run writes `results/<task>/<model>/<agent>/<id>/`. Launching a task twice
with one agent and model therefore keeps both results, as two trials.


The wizard does not offer `--tool-layer`. To change it, start the run from the
command line with `--keep-container` and attach to it, as described in [Watching
a run](/webui/run-view#runs-from-the-command-line).

## What a launch does

Each launched task runs

```sh
ssebench run --model=<model> --agent=<agent> --task=<task> \
    --mode=<mode> --run-id=<launch id> --keep-container --local=<directory> \
    --egress=<policy>
```

with `--catalog=<location>` instead of `--local` for a catalog task, no `--model`
for the `reference` agent, and `--difficulty`, `--timeout`, `--plugin`, `--task-kind`, `--hint-level`, `--detect-grader`, `--judge-model`,
`--judge-budget` and `--agent-setting` when you changed them. The command runs in `SSEBENCH_PATH` (the
checkout, by default the directory above `webui/`) with the environment of the
web UI server, so `COMPOSE_PROJECT_NAME`, `LITELLM_PORT` and `SSEBENCH_REGISTRY`
in that environment or in `.env` decide which proxy stack and images the run
uses. The arguments are passed as an argument vector, never through a shell.

`--run-id` sets the label `ssebench.run-id` on the run's container, and the web
UI finds the run by it through the backend (`ssebench runs list`). The launch ID
is a fresh UUID for every launch, and the run's ID everywhere in the UI.

The server accepts only a model from `models/`, an agent from `agents/`, plugins
from `plugins.yaml`, a local task from the local dataset, a task kind and hint
level that the local task declares, a judge for `detect` runs graded by the judge only, and settings
that the agent declares, of their type and within their bounds. It rejects
anything else with a `400`. The kinds and levels of a catalog task are left to
`ssebench run`, which refuses those the task does not declare before it starts
anything.

## Following a launch

Each launch gets a card in the sidebar that reads **Launching...** with the task
ID. While it is there:

- Click the card to read the output of the command: the proxy start, the image
  builds, then the container's output. The view keeps the last 5000 lines and
  shows the command at the top, including the absolute path of the checkout.
- **Cancel** (the cross on the card, or the button in the view) stops the
  launch. It works only until the container exists.
- A launch that fails turns the card red, with the exit code, for example
  `Process exited with code 1`, or `The run ended without starting a container`.
  The output tells why; **Dismiss** removes the card.

While a launch runs, the bottom **Logs** tab of the run you are looking at shows
a **Launching** badge. Those logs belong to that run, not to the launch; the
launch output is in the sidebar card.

The web UI finds the run's container by the run ID that it passed to the CLI, so
each launch gets its own container even when you launch the same task several
times, or others use the same Docker daemon. When the container appears, the card
is replaced by a tab for the run. The web UI switches to it if you were watching
the launch, and otherwise leaves your view alone. See [Watching a
run](/webui/run-view).

## What a launched run leaves behind

The container of a launched run stays after grading, because of
`--keep-container`. The `ssebench run` process that started it keeps running in
the background of the web UI server until the container stops. Then it does what
it does for every run:

- `results/<task>/<model>/<agent>/<id>/` in the checkout, where `<id>` is the
  launch's ID, has `result.json`, `archive/dialog.jsonl`, `final.patch` and the
  logs, which the container writes;
- `summary.json` in that directory, the run summary, records the run's
  settings, the grade and the model spend. [Results format](/concepts/results)
  describes both.

Stop the container when you have looked at it; see
[Containers](/webui/run-view#containers). The summary is written when the run has
its grade, so the run is in the report before you stop its container.
Sending SIGTERM to the `ssebench run` process (`kill <pid>`) stops the container
too, and the CLI still writes the summary, from whatever the run had produced.
A kept container serves its API for as long as it runs.

A launched run goes on when the web UI server stops, and still writes its
summary. After a restart, the run is in the list as soon as its container exists;
its launch card and the launch output are gone. A launch that is still building
its images goes on too: it starts its container later and then spends, and until
then the page neither shows it nor can cancel it.

Some ways to stop the server reach the `ssebench run` processes as well:

- <kbd>Ctrl</kbd>+<kbd>C</kbd> in the server's terminal stops their containers,
  and the runs are recorded with what they had produced.
- Closing that terminal ends the processes; do not count on a summary.
- Stopping the container or the pod that the server runs in ends the processes,
  while the runs themselves go on and keep spending. These runs get no summary.
  After the restart you can stop them from the list.

To keep the runs, stop the server with `kill <pid>` instead.

### Sidecar runs

A sidecar run with `--keep-container` keeps two containers and two volumes, all
labelled `ssebench.run`. The web UI tracks the task container, which holds the
daemon. The agent container has no web UI label and is not listed. Stopping the
run stops both containers, and removing it removes both and their volumes.

The evaluator of a sidecar run runs in the agent container, and writes the grade to
the results directory that both containers mount. The **Evaluation Result** card
in the agent dialog shows it from the daemon, or, when the daemon has none, from that directory on
the host.

## Next steps

- [Watching a run](/webui/run-view): the dialog, the diff, the terminal and the
  grade
- [Security model](/webui/security): who can launch runs
- [CLI](/reference/cli#ssebench-run): every option of `ssebench run`
