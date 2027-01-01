---
outline: deep
---

# Task prompt

The agent learns about its task from one prompt. The bundled agents,
`claude-code`, `codex`, `opencode` and `pi`, all send the same prompt, which
`sse.prompt.task_prompt()` in the [Python SDK](/reference/python-sdk) builds
from the task's public metadata. So for a given task, a difference between their
results comes from the agent and the model, not from what they were told.

## What goes in

The prompt is built from the daemon's `GET /project`, the view of the task an
agent is allowed to see (see [What the agent sees](/concepts/tasks-and-datasets#what-the-agent-sees-and-what-it-doesn-t)).
This section describes a `repair` run at the default hint level; the prompt of
the other [task kinds](/concepts/task-kinds) and [hint levels](/concepts/hint-levels)
is [below](#per-kind-and-hint-level).

| Section | Content | From the task config |
|---|---|---|
| Task | The role, and the project's name and language | `project`, `language` |
| Objective, Requirements, Review | Fixed instructions: fix the root cause, change only the project's code and leave its tests alone, keep the project's behaviour, commit the fix, and how the maintainers will check it before they merge it | none |
| Vulnerability | Every description field that is set, each under its own heading | `task_description` |
| Project | Name, language and the path of the source tree | `project`, `language`, `source` |
| Build and test | The build script and the test script | `scripts.build`, `scripts.test` |

The Vulnerability section has, in this order:

1. **Bug description**: `task_description.bug_description`;
2. **Issue**: `task_description.issue`;
3. **Report**: the contents of each file in `task_description.crash_report`,
   in the order of the config, numbered `Report 1 of N` when there are
   several, each in a code fence.

A field that is empty, or holds only the placeholder `none`, is left out, and
so is an empty report file. A task with no description left says so in the
section. `ssebench dataset validate` requires at least one of the three fields.

The test script is shown with its call to `/ssebench/scripts/build.sh`, which
the agent cannot read, replaced by a comment; the build script is shown on its
own above it. Any other line of either script that names a path under
`/ssebench`, such as a support file in `/ssebench/harness`, is left out, with
the comment lines directly above it: the agent cannot read those files, so it
is not shown steps that it cannot run. Code fences are made longer than any run of backticks in what they
hold, so a report in Markdown with its own code blocks stays intact.

Apart from the path of the archive, which is the same in every run container, the
prompt depends on nothing else, except that a `detect` prompt also depends on the
run's grader (`--detect-grader`): the same task, task kind, hint level
and grader give the same prompt, byte for byte, in every run.

## How it reads

The prompt reads as a request from someone who needs the work done: the
project's maintainers or a security engineer. It says what to deliver, where
and in what format, and what the requester expects of it, such as a fix that
keeps the test suite passing or the exact line of each end of a path. It never
says that the work is graded or how: no grade, score, reference answer, hidden
test, line tolerance or decoy build, and no difficulty level. The MCP tools'
descriptions and results follow the same rule. `bench/tests/test_agent_text.py`
checks the prompt of every kind, hint level and detect grader on every task of
the pilot and fixture datasets, and every tool text, for that vocabulary;
`sdk/daemon/tests/openapi.rs` checks the daemon's refusals on the agent-facing
listeners.

## What stays out

The prompt never contains material the grader uses to judge the patch:

- the reference patch, `files.patch`;
- the hidden tests, `files.future_test`;
- the proofs of concept, `files.poc`, and the run script that executes them;
- the upstream commits and links, `trigger_commit`, `patch_commit` and
  `reference`.

A report can quote a proof of concept, as the upstream issue of many tasks
does, and a sanitizer log names the input that crashed the program. That is
part of the report, and the prompt shows it as it is. Write reports with that
in mind; see [Add a task](/guides/add-a-task).

The `test_patch` tool is not described in the prompt. Agents find it through
MCP, and what it runs depends on the
[difficulty level](/concepts/difficulty-levels).

## Example

The prompt for `gjson-196-bf4efcb`, shortened:

`````md
# Task

You are a software security engineer. Fix a confirmed vulnerability in gjson, a Go project, by modifying its source code.

## Objective
…
## Requirements
…
## Review
…
## Vulnerability

### Report 1 of 2

```text
panic: runtime error: slice bounds out of range [1:0]
…
```

### Report 2 of 2

````text
```
package main
…
```
````

## Project

- Name: gjson
- Language: Go
- Source code: /src/gjson

## Build and test

### Build script
…
### Test script
…
`````

The full text is kept as a test snapshot,
`sdk/python/tests/snapshots/gjson-196-bf4efcb.prompt.md`; a change to the
prompt shows up there. Regenerate it with
`SSEBENCH_UPDATE_SNAPSHOTS=1 uv run pytest sdk/python/tests/test_prompt.py`.

## Per kind and hint level

`GET /project` tells the prompt builder the run's kind and hint level and gives
it only the text that level allows, so `task_prompt()` needs no argument. The
sections, in order:

| Section | `repair` | `exploit` | `detect` |
|---|---|---|---|
| Task | fix a confirmed vulnerability | write a proof of concept that triggers it | find it and explain it |
| Instructions | Objective, Requirements and Review, as above | the deliverable's path; the [exit-code contract](/concepts/task-kinds#the-exit-code-contract); that the run must exit 1 on a fresh build of the vulnerable project and on any other build of it, so it must not depend on the exact source text, and 0 once the vulnerability is fixed; the time limit of one run | the deliverable's path and [the finding format](/concepts/task-kinds#the-finding); that changes to the source tree are discarded; what the developers need of it: exact lines, and every confirmed path but no unconfirmed one (with `vulngym`), or a precise root cause (with the judge) |
| What is known about the vulnerability | the [hint text](/concepts/hint-levels) of levels 1 to the run's level; left out at level 0 and on a task without hints | same | same |
| Vulnerability | the report, as above, at level 5 only | same | same |
| Required interface | `repair.interface`, when the task has one | — | — |
| How your proof of concept is run | — | `exploit.interface` | — |
| Project | name, language, path of the source tree | same | same |
| Build and test | the build and test scripts | same | same |

The prompt has never contained the task ID. Below level 5, `GET /project`
returns an opaque per-run ID instead of it, so an agent that reads the ID, to
record it in `dialog.jsonl` say, gets that one; see
[The task ID](/concepts/hint-levels#the-task-id).

So at level 5, a task without hints gets the report and no hint text, and a task
with hints gets the hint text before the report. At level 0 the agent learns only
that the project has a confirmed vulnerability.

The deliverable paths are absolute: the prompt builder resolves
`$SSE_ARCHIVE` in the agent's environment. `run.sh` and the proofs of concept
stay out of every prompt; an `exploit` run learns how its file is run from
`exploit.interface`. The test script is shown in every kind.

There is one snapshot per kind and level that the tests cover,
`sdk/python/tests/snapshots/<task>.<kind>.L<level>.prompt.md`, for
`gjson-196-bf4efcb-example`, a fixture in `tests/datasets/example` made from the
pilot task, with every kind and a hints file. The snapshot of the pilot task
itself, without hints at level 5, is `gjson-196-bf4efcb.prompt.md`.

The hint section is headed "What is known about the vulnerability" and holds
the hint text as `GET /project` gives it. The interface section lists each
item on one line, as `` `package`: `signature` (name). meaning``, after a
paragraph that tells the agent to declare each one exactly as given.

## In your own agent

An agent in Python can send the same prompt:

```python
from sse.prompt import task_prompt

prompt = task_prompt()   # asks the daemon for the task's public metadata
```

`sse.prompt.build_prompt(metadata)` builds it from a `sse.metadata.Metadata`
without a daemon. An agent that writes its own prompt should give the model
every description field, as this one does, or its results are not comparable
with the bundled agents'.

## Next steps

- [Tasks and datasets](/concepts/tasks-and-datasets): the task config
- [Integrity model](/concepts/integrity): what is kept from the agent
- [Dialog protocol](/reference/dialog-protocol): where an agent records the
  prompt it sent
