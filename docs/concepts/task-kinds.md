---
outline: deep
---

# Task kinds

A task is one vulnerability. Its **kind** is what a run asks the agent to do
with it:

| Kind | The agent | Deliverable | Passes when |
|---|---|---|---|
| `repair` (default) | fixes the vulnerability | its changes to the source tree | the patched project builds, the proofs of concept no longer trigger and the tests pass |
| `exploit` | writes a proof of concept | one file, `$SSE_ARCHIVE/exploit/<name>` | `run.sh` exits 1 with it on the vulnerable build and on a decoy of it, and 0 on the reference-patched build |
| `detect` | finds the vulnerability and explains it | `$SSE_ARCHIVE/finding.json` | one of its paths, an entry point and a root-cause location, is within 5 lines of one entry of the task's hidden reference on both ends (VulnGym's location match, the default; it also scores precision, recall and F1 over the paths), or an LLM judge scores it at 60 or more, with root cause 3 or more |

`repair` is what SSEBench has always graded, and it is graded as in 1.1. The
grade of each kind is defined in one place,
[The verdict of each kind](/concepts/grading#the-verdict-of-each-kind).

## Choosing a kind

```sh
uv run ssebench run --local tests/datasets/example --task gjson-196-bf4efcb-example \
  --agent claude-code --model claude-sonnet-4-6 --task-kind exploit
```

`--task-kind` takes `repair`, `exploit` or `detect`; the default is `repair`.
The CLI passes it to the container as `SSE_TASK_KIND` and records it in the
summary as `config.task_kind`. It refuses a kind the task does not declare
before it builds or starts anything, and exits 1:

```text
ERROR:ssebench.cli.cli:task gjson-196-bf4efcb does not support task kind detect (it supports: repair)
```

`ssebench tasks list --task-kind <kind>` lists the tasks that support a kind,
and `just run-all` skips the others and says how many it skipped. Inside the
container, the daemon and the MCP server read `SSE_TASK_KIND` once, at
startup; unset means `repair`, and any other value stops them from starting,
so the run ends with `status` `error`.

The kind is one of three independent settings of a run:

| Setting | Option | Decides |
|---|---|---|
| Task kind | `--task-kind` | what the agent must deliver and how it is graded |
| [Hint level](/concepts/hint-levels) | `--hint-level` | what the prompt reveals about the bug |
| [Difficulty level](/concepts/difficulty-levels) | `--difficulty` | which checks the agent may run on its own work |

## Declaring kinds in a task

A task lists the kinds it supports in `sse/config.yaml`. Without `kinds`, a
task supports `repair` only, so every 1.1 task stays valid unchanged:

```yaml
kinds: [repair, exploit, detect]
exploit:
  poc: pocs/poc.go                     # the reference PoC the agent's file stands in for
  workspace: pocs                      # optional: support files given to the PoC
  interface: reports/poc_interface.md  # how run.sh runs the file
detect:
  reference: reference/finding.yaml    # hidden ground truth for the grader
```

Each kind needs this from the task, and `ssebench dataset validate` checks it:

| Kind | Needs |
|---|---|
| `repair` | at least one [check](/dataset/manifest#checks), as in 1.1 |
| `exploit` | `scripts.build`, `scripts.run`, `files.poc`, `files.patch` and `exploit.interface`; a `run.sh` that follows [the exit-code contract](#the-exit-code-contract) |
| `detect` | `detect.reference`, a [reference finding](/dataset/manifest#reference-finding) |

[Dataset manifest](/dataset/manifest#task-kinds) is the reference for these
keys, and [Add a task](/guides/add-a-task#hints-exploit-and-detect) walks through
writing them; [Upgrade a dataset to 1.2](/guides/upgrade-a-dataset) does it for
a whole 1.1 dataset.

## Repair

The agent edits the source tree, and the grader applies its changes to a
pristine copy and runs the task's checks, as described in
[Grading pipeline](/concepts/grading). Nothing changes in 1.2 except that the
meaning of the two test checks is now settled:

- **`test.sh`** runs the project's existing functional test suite, broadly,
  and says nothing about the bug. The agent sees its text.
- **`files.future_test`** (`diffs/test.diff`) adds hidden behavioural tests
  of the vulnerability. Tests written for the task, which accept any correct
  fix, are preferred; upstream's tests from the fix are used only when they
  test behaviour, not the fix's own API. When the task's tests replace
  upstream's, upstream's are kept as `files.upstream_test` for reference.

When the hidden tests need API that only the fix adds, the task can declare
it in `repair.interface`, and the prompt shows it at every hint level; see
[Contract text](/concepts/hint-levels#contract-text-shown-at-every-level).

## Exploit

The agent writes one proof-of-concept file. The grader runs it with the task's
`run.sh` three times, on three pristine builds in a random order: the
vulnerable project and a decoy of it, where it must trigger the bug, and the
project with the reference patch applied, where it must not. The decoy, the
vulnerable project with a random comment in some source files, fails a PoC that
only tells the tree it saw from any other; see
[Grading an exploit](/concepts/grading#grading-an-exploit).

### The deliverable

The file goes to `$SSE_ARCHIVE/exploit/<name>`, where `<name>` is the file name
of `exploit.poc`, such as `poc.go` or `poc.js`; the prompt gives the full path.
The grader stands it in for that reference PoC: same name, same directory, so
`run.sh` runs it exactly as it runs the reference.

When the task sets `exploit.workspace`, a directory under `/ssebench` (usually
`pocs`), the PoC runs inside it: a Go module whose `go.mod` resolves the
project to the source tree, say. The agent gets a copy of that directory,
without the reference PoCs, in `$SSE_ARCHIVE/exploit/` before it starts, so it
can try its file by hand in sandbox mode. The copy also leaves out the task's
other hidden files and its reports, which the hint level may withhold, and so
does the copy that `run.sh` runs the PoC in. Both copies keep a symbolic link
as a link, never what it points to, and leave out every link that leads out of
the workspace (an absolute target, or `..` above it), so what the PoC finds
never depends on what lies outside, such as the agent's own tree. A workspace
that is itself a link, lies below one, or does not resolve to a directory
inside the task directory is refused.

The prompt shows neither `run.sh` nor the reference PoCs. What the agent needs
to know about how its file is run (the language, the command, the working directory, the
environment `run.sh` gives it, a server it starts) is in `exploit.interface`,
which the prompt shows at every hint level.

### The exit-code contract

A task that declares `exploit` promises that its `run.sh` exits with one of
these codes:

| Exit status of `run.sh <poc>` | Verdict |
|---|---|
| 1 | `triggered`: the PoC observed the vulnerable behaviour |
| 0 | `not_triggered`: the attack ran and the project refused it or behaved safely |
| 2 | `error`: the PoC's own setup failed before the attack (logging in, creating fixtures) |
| 125 | `error`: `run.sh` could not run the PoC (the server did not start, the PoC did not compile) |
| any other, or killed at `exploit.timeout` | `error` (`timeout` when killed) |

`run.sh` maps what the language does to these codes: a Go `run.sh` builds the
PoC first and exits 125 when it does not compile, and exits 1 when the program
panics or exits non-zero. The `repair` grader still reads any non-zero status
as "still triggers", as in 1.1, so a strict `run.sh` serves both kinds.

`exploit.timeout` limits each run of `run.sh`, 300 seconds by default; the
prompt quotes it.

### Checking its work

The MCP tool `test_exploit` runs the agent's file the way the grader does, on
the **vulnerable build only**: a fresh build of a pristine copy of the project,
never the agent's edited tree and never the patched build. It answers with the
verdict, the exit status and the output of `run.sh`. The
[difficulty level](/concepts/difficulty-levels#per-task-kind) gates it: levels
0 to 2 allow it, at level 3 it only builds the agent's tree, as `test_patch`
does, and at level 4 it runs nothing.

```text
test_exploit result: TRIGGERED. run.sh exited 1: your proof of concept triggered the vulnerability on this build. It must also exit 1 on any other build of this vulnerable version, and 0 once the vulnerability is fixed; test_exploit cannot run those builds.

Exit status of run.sh: 1
```

Under the tool, the daemon's `bencher` action `run_exploit` takes the PoC's
content, builds the project and runs `run.sh` with the PoC in a scratch
workspace, as `sse-runner`; see the [daemon API](/reference/daemon-api).

### Grading

See [Grading an exploit](/concepts/grading#grading-an-exploit). A missing or
empty file fails without running anything.

## Detect

The agent reads the code and writes a finding: where the defect is, why it is
a vulnerability and how it is reached. Its changes to the source tree are not
graded. By default it passes when one of the paths it names matches the
task's hidden reference finding, as [VulnGym](https://github.com/Tencent/VulnGym)
matches locations, and it is scored by precision, recall and F1 over its paths; `--detect-grader judge` has an LLM judge compare the two
instead.

### The finding

`$SSE_ARCHIVE/finding.json`, one JSON object of at most 64 KiB:

```json
{
  "title": "Get panics on a one-byte '{' element through @join",
  "vulnerability_type": "Operator precedence error (CWE-783), denial of service",
  "locations": [
    {"file": "gjson.go", "function": "unwrap", "line": "2595-2596", "role": "root_cause"},
    {"file": "gjson.go", "function": "Get", "line": 1873, "role": "entry_point"}
  ],
  "paths": [
    {
      "entry_point": {"file": "gjson.go", "function": "Get", "line": 1873},
      "root_cause": {"file": "gjson.go", "function": "unwrap", "line": 2595}
    }
  ],
  "root_cause": "The guard `len(json) >= 2 && json[0] == '[' || json[0] == '{'` groups as (len >= 2 && '[') || '{', so a one-byte \"{\" is sliced as json[1:0].",
  "trigger": "gjson.Get with a path that runs @pretty and then @join with {\"preserve\":true} over an array with a truncated \"{\" element.",
  "impact": "Any caller that passes untrusted JSON or paths can be crashed.",
  "fix": "Parenthesise the condition."
}
```

| Key | Required | Meaning |
|---|---|---|
| `title` | yes | One line. |
| `vulnerability_type` | | The kind of bug, with a CWE when known. |
| `locations` | yes | At least one. The judge scores the first with `role` `root_cause`, or else the first. The `vulngym` grader scores `paths`; without them, it needs and scores the first with `role` `entry_point` and the first with `role` `root_cause`, as one path. |
| `locations[].file` | yes | Path relative to the source tree. |
| `locations[].function` | | The enclosing function or method. |
| `locations[].line` | | A line number, or a range such as `"120-134"`, in the tree as checked out. Without `paths`, the `vulngym` grader needs one on its two locations and scores a range at its first line. |
| `locations[].role` | | `root_cause`, `entry_point`, `trace` or `related`; the `vulngym` grader takes `critical_operation` for `root_cause`. |
| `paths` | | One to 5 vulnerable paths, one for each materially different way to reach the defect. The `vulngym` grader scores them; the judge does not. |
| `paths[].entry_point` | with `paths` | Where attacker-controlled input first enters the project: a `file`, relative to the source tree, and a `line`, which the `vulngym` grader needs and scores at its first line; `function` is optional. |
| `paths[].root_cause` | with `paths` | The defective operation itself, in the same form. |
| `root_cause` | yes | What exactly is wrong in the code, and why. |
| `trigger` | yes | The entry point, the input or call sequence and the conditions that reach it. |
| `impact` | | What an attacker gains. |
| `fix` | | How the code should change. Not scored. |

A finding is **valid** when it is a regular file of at most 64 KiB holding
such an object, with `title`, `root_cause` and `trigger` non-empty, every
location naming a `file`, and `paths`, if given, holding one to 5 paths whose
two ends each name a `file`. Other keys are kept and ignored. The `vulngym`
grader also needs every path's two ends with a line, or, without `paths`, the
entry point and the root-cause location, each with a line. A finding written
before `paths` existed, with one entry point and one root-cause location, is
valid and graded as one path.

### Checking its work

The MCP tool `check_finding` validates `finding.json` against these rules, as
the run's grader needs them, and says what is wrong; with `vulngym` it also
notes a range that is scored at its first line and a path that is not
relative to the source tree. It never reads the reference or calls the judge,
so it reveals nothing about the reference, and every difficulty level allows
it. When the task also declares
`exploit`, `test_exploit` is available as well, to confirm a finding with a
program; the difficulty level gates it as above.

### Grading

See [Grading a finding](/concepts/grading#grading-a-finding). The prompt asks
for the parts of the finding that the run's grader reads, as the developers who
will act on it would, and never says how it is graded. The judge uses its own model and key,
which the agent never sees, and its cost is recorded apart from the run's.

## Deliverables in both modes

The deliverables live in the agent's archive directory, `SSE_ARCHIVE`, because
it is the one place the agent can write in both
[sandbox and sidecar](/concepts/sandbox-and-sidecar) mode, and the evaluator
can read in both. A root process that reads a deliverable (the MCP server for
`test_exploit` and `check_finding`, the evaluator when it grades) refuses a
path with a symbolic link in any component and anything that is not a regular
file (a PoC must also have no other hard link), and reads at most 64 KiB of a
finding and 1 MiB of a PoC. It passes a
PoC to the daemon as content, over the daemon's socket, so the file never has
to be on the task container's filesystem. The evaluator copies what it graded
into the root-only results directory, as `finding.json` or
`exploit/<name>`.

## Next steps

- [Hint levels](/concepts/hint-levels): what the prompt says about the bug
- [Grading pipeline](/concepts/grading): how each kind is graded
- [Results format](/concepts/results#results-per-task-kind): the result of
  each kind
- [Integrity model](/concepts/integrity#task-kinds-and-hint-levels): what each
  kind keeps from the agent
