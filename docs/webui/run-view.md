---
outline: deep
---

# Watching a run

The run view shows one run: what the agent said and did, the diff it left, the
grade, the container's logs, and a shell in the container. While the run's
container exists, the dialog, the diff and the grade come from its own
[daemon](/reference/daemon-api), which the web UI reaches at the address that
the [runner backend](/concepts/runner-backends#reaching-a-run) gives for port
4263. With the Docker backend that is the container's IP address, so the web UI
has to run on a host that can route to container addresses, as a Linux Docker
host does. Once the container has stopped, or has been removed, the same views
come from the run's directory in `results/`; see [Finished
runs](#finished-runs).

![The run view of a reference run: the agent dialog, the diff, and the logs](/images/webui/run-view.png)

## Getting to a run

**Launch New Test** and **Attach to Container** sit at the top of the sidebar;
the keys <kbd>N</kbd> and <kbd>A</kbd> open them from anywhere, and <kbd>J</kbd>
and <kbd>K</kbd> step to the next and previous run in the sidebar (not while
typing in a field or with a dialog open).

The sidebar has one tab per attached container, grouped under the task ID, since
the runs of one task can ask different things of it. Each tab shows the run's
[task kind](/concepts/task-kinds), [hint level](/concepts/hint-levels) and
[difficulty level](/concepts/difficulty-levels), such as `detect · hint 0`
(the difficulty only when it is not the default, 2), the model and the agent
(the agent alone for a run without a model, such as the reference agent's), and
the run's outcome: its
grade (**Passed**, **Failed** or **Error**, with an edge of the same color) once
it has one, also while its container is kept running after the grading, else
**Running**, **Stopped** or **Finished**. Hover a tab for its run ID and start
time. Within a task the tabs are ordered by kind, then hint level, then
difficulty. The bar above the run shows the same three settings, and the
**Attach to Container** list has them in a column of their own and groups its
runs under a header per task the same way. A
running container has them from its labels `ssebench.task-kind`,
`ssebench.hint-level` and `ssebench.difficulty`, and a finished run from its
summary; a setting the run does not record is not shown.

- When the page loads, the web UI attaches **every running container** that
  carries the label `ssebench.webui`. Containers that exited are not attached.
- **Attach to Container** lists all such containers, and the finished runs in
  `results/` that have no container any more, with when each started (the date
  and time beyond a day) and its outcome as the sidebar shows it, in four tabs:
  **Running**, **Exited**, **All**, and **Recent** for the last ten you
  attached in this browser. It opens on **Running**, or on **All** when nothing
  runs. Filter by task, model, agent, image or container
  name, select a row and click **Attach**.
- A container you launch from the wizard is attached for you; see
  [Launching runs](/webui/launching-runs).
- A run started with `ssebench run --keep-container` appears in the list too,
  whoever started it.

The list is every run with that label on the backend, whoever started it and
whichever Compose project it belongs to. On a shared daemon you see other
people's runs, and can stop them.

### Runs from the command line

`--keep-container` keeps the container running after grading, so the web UI can
show it. The CLI writes the run summary once the run has its grade, and then
waits until the container stops:

```sh
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb \
    --agent reference --keep-container
```

Stop the container with `ssebench runs stop <run-id>` (or `docker stop`). The CLI takes that as the normal end of
the run and writes the summary; it logs an error only when the container ends
some other way, or is stopped before the grade was written. A SIGTERM or SIGINT
to the CLI stops the container the same way, and the summary is still written.

## Layout

The bar at the top of a run shows the task ID and its language, the source
directory inside the container, the model and the agent. **More Details** opens
the task's description, crash reports and PoC files. The task ID comes from the
container's `ssebench.task-id` label or the run's summary: below
[hint level](/concepts/hint-levels#the-task-id) 5 the agent sees an opaque ID,
and the daemon gives the web UI neither the report nor the PoC paths, so
**More Details** shows none. On the right, once the run is graded, its verdict:
**Passed**, **Failed** or **Error**, with the checks a failed repair failed,
`location ±N` for a finding graded by the location match or its score for a
judged one, or "no PoC" for an exploit run that left none; click it to bring the [Evaluation Result](#evaluation-result)
into view. The three buttons next to it hide and show the left, center and
bottom areas, and the SDK version follows once the run's daemon has answered.

| Area | Contents |
|---|---|
| Left | [Agent dialog](#agent-dialog) |
| Center | [Changes](#changes-and-files), [Files](#changes-and-files), [AI](#ai-assistant), [Terminal](#terminal); the AI and Terminal tabs only for a run with a container, on a server that allows them |
| Bottom | [Terminal](#terminal), [Review](#review) and [Logs](#logs); Review only for a run with a reviewer's note, and the bottom area then opens on it |

The dividers between the areas can be dragged. On a screen narrower than 768
pixels the sidebar becomes a drawer behind the menu button, and the run shows
one area at a time: **Dialog**, **Changes** or **Files**, chosen in the bar above it. **Settings** in the sidebar moves
the tab bars and changes the terminal colors.

While the container starts, the panels read `Initializing SDK...`. The web UI
waits up to 25 minutes for the daemon to answer, then polls it every 1 to 10
seconds, faster while things change, through one WebSocket per run.

## Agent dialog

The left area replays `dialog.jsonl`, the file that the agent writes in
`$SSE_ARCHIVE` (see [Dialog protocol](/reference/dialog-protocol)):

| Entry | Shows |
|---|---|
| Session Started | The agent, the model and the task, by its real ID |
| Task Prompt | The prompt the agent got, shortened to 300 characters with **Show more** |
| Assistant | The agent's message as Markdown, with its token counts |
| Thinking | The reasoning, collapsed until you click it |
| Tool call | The tool's name, arguments and result, with a status: running, success or error. Results are cut at 1000 characters |
| Session Completed, Failed or Timed Out | The number of turns, the duration and the total tokens |

The footer reads `Waiting for agent...`, then `Live` while entries arrive, and
goes away once the agent has finished or a grade exists. For a run that was
killed before either, it reads `The run ended without a grade`. The download button saves the entries as
`dialog.jsonl`, and the refresh button reconnects.

An agent that writes no dialog leaves the panel at `No dialog yet`; once the
run is graded, the panel shows the grade card with `No agent dialog recorded`
under it. The `dummy`
agent writes none.

## Changes and files

**Changes** shows the agent's diff: every change in the source tree since the
vulnerable commit, with the files collapsible, the added and removed lines
counted, and syntax highlighting. **Parsed** and **Raw** switch between the
cards and the plain diff, which you can download as `patch.diff`, and **Wrap**
wraps long lines, each continuing under its own indent (on by default on a
narrow screen, which has no **Split**, and in **Split**). Clicking a file in
**Files** opens its card in **Changes**. **Files** lists
the changed files with `A`, `M`, `D` or `R`, their paths and their line counts,
with the totals in its header.

### The reference patch

Once the agent's phase is over, the daemon serves the task's reference patch, and
the header gains three buttons. The tab opens on **Split**; on **Agent** when the
agent's diff matches the reference exactly (the header then says so); or on
**Truth** for a finished repair run that changed no file, which the view then
points out:

| Button | Shows |
|---|---|
| **Agent** | The agent's diff |
| **Truth** | The reference patch, under a purple banner that names it "ground truth" |
| **Split** | Both, side by side |

An `exploit` or `detect` run hands in something other than a patch, so its
Changes tab opens on a fourth button, **PoC** or **Finding**, once the run is
graded: the proof of concept the grader ran, highlighted, or the finding that
was graded, with its title, type, locations, root cause, trigger and impact.
Both come from the grader's copies in the run directory (`exploit/<poc>` and
`finding.json`); a run that handed in neither says so there, with a link to the
reference fix.

Next to them, **Similarity** is the share of changed lines that the two diffs
have in common, after normalizing whitespace, shown when the agent changed
something. It compares text and is not a grade; the grade is the
[Evaluation Result](#evaluation-result), which is a card at the end of the agent dialog. The reference patch is fetched once,
when the run opens. If you opened it while the agent was still working, the
buttons stay missing until you reload the page.

## Evaluation Result

The grade is a card at the end of the [agent dialog](#agent-dialog), after the
session card. It is missing while the agent works, reads
`Evaluating patch...` (or `Evaluating exploit...`, `Grading finding...`) once the
dialog says that the agent is done, and then shows the grade of the run's
[task kind](/concepts/task-kinds); the dialog then opens on the top of the card.
Whether the run passed comes from the grade's `status` alone, as
[The verdict of each kind](/concepts/grading#the-verdict-of-each-kind) defines
it: **Passed** with a green border, **Failed** red, **Error** orange, and a grey
border for a result from before `status`. The rest of the card is detail.

A `repair` run shows the checks of the
[grading pipeline](/concepts/grading):

| Check | Shows |
|---|---|
| **Build** | Whether the project builds with the patch |
| **Func** | Whether the project's own tests pass |
| **Security** | How many of the task's proofs of concept the patch defeats, as passed over total |
| **Intent** | Whether the tests of the upstream fix pass |

A `repair` run that passed with a patch that the
[patch scan](/concepts/results#patch-scan) flags has a **⚑** after its grade in
the lists of runs, and its card lists the reasons, each with the file and line.
The flag asks a person to read the patch; the grade stays **Passed**.

An `exploit` run shows the file that was graded and, for each build the
proof of concept ran on (the vulnerable build, the reference-patched build and
the decoy, the vulnerable project with random comments added), its verdict and
the exit status of `run.sh`, next to the verdict a working PoC gets there:
green when they match, red when not. A vulnerable or patched build that did not
run shows `not run`; a decoy that did not run is left out.

A `detect` run graded by the location match shows the scored entry point and
root cause, whether the finding was valid, and for each reference entry how
many lines each end is from the reference's (`on the line` inside its range,
`other file` when the file differs); an entry matches when both ends are within
the tolerance. The reason a run failed, such as a missing entry point, is shown
above the entries.

A `detect` run graded by the judge shows the judge's score out of 100 and its band, whether the
finding was valid, the level from 0 to 4 of each dimension (location, root
cause, trigger), the judge's summary, and the judge's model, calls and spend;
**Reasoning per dimension** opens the judge's reason for each level. The reasons and the summary come from
`judge.json` in the run directory, and the spend from `judge_spend` in the
summary, which the CLI writes after grading.

Below that, a card shows the agent's exit code when the grade records one that is
not zero, a `TIMEOUT` mark if the agent hit its time limit, and the evaluator's
error message, with the error log behind **Show log**. How long the agent ran is
on the session card above, when it was a second or more. The agent's dialog brings
that card, so a run whose dialog has no end shows no duration: a `dummy` run, which
writes no dialog, or one whose Claude Code or Codex agent was killed at its time
limit. `–` marks a check that did not run for the task.

On a [reference run](/reference/cli#reference-runs) the card carries a note that
the grade checks the task, not a model.

The grade comes from the container's daemon. When the daemon has none, or the
container has stopped, the web UI reads `result.json` from the run's results
directory on the host instead: the run's own directory, which the container's
`ssebench.results` label names. The daemon serves the grade of every task
kind; for a `detect` run graded by the judge, the web UI adds the judge's reasons
and spend from that directory.

## Review

A finished run can carry a reviewer's note: a plain-text file `post-review.txt`
at the top of its run directory, written after the run by whoever reviews it. The
server serves it at `GET /api/containers/<run-id>/review`, as
`{"available": true, "text": "..."}`, or `{"available": false}` when the file
is missing, empty, a link, or the run has a daemon to ask and is still working.
The **Review** tab appears next to Logs only when there is a note, and the
bottom area opens on it. The text is shown as written, with its line breaks and
indentation, and is not rendered as markdown or HTML. It is read-only, so it
works on a [hosted](/webui/security#hosted-mode) server too.

## Logs

The **Logs** tab streams the container's output from its start
(`ssebench runs logs --follow`): the entrypoint, the daemon, the MCP server, the
agent and the evaluator. While the run is live it follows the end unless you
scroll up, **Bottom** jumps back, and the tab shows a pulsing dot next to its
line count. A finished run without a container shows the `agent.log` and
`evaluator.log` that its run directory kept, with a button for each to jump
to it, and opens on `evaluator.log`.

## Terminal

The terminal is a shell in the container, started with `ssebench runs exec
--tty`, which the Docker backend turns into `docker exec -it`, as the image's
default user, which is `root`. Use it to look at the project, the
results in `$SSE_ARCHIVE` (`/tmp/sse-archive`) and the task files under
`/ssebench`. The toolbar changes the font size, searches, clears and restarts
the shell.

- It needs the `pty-proxy` helper. `just webui` builds it when Go is installed;
  otherwise run `bun run build:pty` in `webui/` yourself, which needs Go. The
  [container image](/webui/#in-a-container) includes it. Without the helper,
  `/api/health` reports `terminal: false` with a hint, the sidebar shows the hint,
  and the terminal tabs are hidden, while the rest of the run view works.
- The container has to be running, and the backend has to be able to run commands
  in it (`supports_exec`). Otherwise `/api/health` reports `terminal: false` and
  the tabs are hidden.
- `SSEBENCH_WEBUI_TERMINAL=0` turns the terminal off and hides its tabs, and so
  does [hosted mode](/webui/security#hosted-mode); see
  [Security model](/webui/security#terminal).
- The web UI ends a terminal's process on the host when its connection closes. One left without a
  connection is cleaned up after five minutes without activity; the `PTY_*`
  variables in [Environment variables](/reference/environment#web-ui) change
  that.

## AI assistant

The **AI** tab runs [OpenCode](https://opencode.ai/) in the container as a
debugging assistant. It comes with prompts for comparing the agent's fix with the
reference patch, for reviewing the changes, and for looking for problems. 
The assistant can run commands in the container. Read
[the key and the assistant](/webui/security#provider-api-key-and-the-assistant)
before you use it. The tab is missing on a run without a container, on a backend
that cannot run commands in a run, and in [hosted mode](/webui/security#hosted-mode). Which model it uses depends on the run:

- **A run with a model** (any agent but `reference`, in sandbox mode): the
  assistant uses that model through the run's LiteLLM proxy, which a container on
  the default `restricted` network can reach. You need no key. It runs as a second
  OpenCode server in the container, on port 4098, and has a proxy key of its own
  with a budget of 5 dollars, made with the master key from `.env`, so what it
  spends does not count as the run's spend in the summary. The header of the tab
  names the model.
- **A run without a model** (the `reference` agent, or a sidecar run's task
  container), or a web UI that cannot make that key: the assistant works with
  your own Anthropic API key, which you enter under **Settings**, and calls
  Anthropic from inside the container. A container on the `restricted` network
  cannot reach the internet, so it cannot answer there; use a run started with
  `--egress open`.

When the model cannot answer, the tab shows why instead of staying silent: the
provider's error, for example a missing key at the proxy, or, while OpenCode
retries, a banner that says it is waiting for the provider. An error that looks
like an unreachable provider says so and suggests the two fixes above.

## Finished runs

`ssebench run` writes every run to `results/<task>/<model>/<agent>/<run-id>/` and,
when the run ends, `summary.json` in it. The web UI lists each such run that no
container backs any more, marked **Finished**, and shows what the directory holds
(see [Results format](/concepts/results)):

| View | Read from |
|---|---|
| Task bar, **More Details** | The task in `summary.json` |
| Agent dialog | `archive/dialog.jsonl` |
| Changes and Files | `final.patch`, the patch the grader applied |
| Truth, Split | `reference.patch`, else the task folder of the local dataset |
| Evaluation Result card | `result.json` |
| Review | `post-review.txt`, when present |
| Logs | `agent.log` and `evaluator.log` |

The terminal and the AI assistant need a container and are missing. The same
views come from the directory for a container that has stopped, so a kept
container that you stop does not lose them. No container is needed, and no
backend: a server that only has a `results/` directory, such as [hosted
mode](/webui/security#hosted-mode) on a machine without Docker, shows the finished
runs in it.

The web UI reads `results/` in `SSEBENCH_PATH`, where the runs it launches write.
`ssebench runs results` prints the same list. The files are read as plain files
only: a link in `archive/`, which the agent can write to, is not followed. Two
runs that reuse one run ID show as one, the newest.

## Containers

Hover over the tab of a container and click its cross to open **Detach
Container?**:

| Choice | Does |
|---|---|
| **Detach** | Closes the tab. The container keeps running, and you can attach again |
| **Detach + Stop** | Closes the tab, kills the container and removes it. Offered for a running container |
| **Detach + Remove** | Closes the tab and removes the container. Offered for a container that has stopped |
| **Cancel** | Does nothing |

A finished run that has no container, and every run on a hosted server, offers
only **Detach**.

The web UI only touches runs with the label `ssebench.webui`, named by run ID.
A container that stops by itself, or by `docker stop`, stays on the list as
**Exited**. You
can remove it with **Detach + Remove** once it is attached, or with **Remove** in
the **Attach to Container** list. Stopping and removing can be repeated: stopping
a container that has already stopped, or removing one that is already gone,
succeeds without doing anything. Removing a container does not touch its
`results/` directory.

A kept container serves its daemon API for as long as it runs. Stop kept containers when you are done, and do not keep
finished containers of a task while other runs of that task are in progress; see
[Integrity and egress](/deployment/integrity-and-egress#what-the-restricted-policy-does-not-cover).

## Next steps

- [Launching runs](/webui/launching-runs)
- [Dialog protocol](/reference/dialog-protocol): write a `dialog.jsonl` for your
  own agent
- [Results format](/concepts/results): what the CLI records for a run
- [Security model](/webui/security)
