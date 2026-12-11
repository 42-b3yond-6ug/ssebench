---
outline: deep
---

# Difficulty levels

The difficulty level decides how much the agent can check its own work while
it runs. It limits the checks that the agent's tools run on its work
(`test_patch` in a `repair` run; see [Per task kind](#per-task-kind) for the
others), and nothing else: the [grader](/concepts/grading) always runs every
check the task has, whatever the level.

Set it with `ssebench run --difficulty LEVEL`; the default is 2. The CLI
passes it to the container as `SSE_DIFFICULTY`, and the run summary records it
as `config.difficulty`.

## The levels

| Level | Name | `test_patch` runs | Withheld from the agent |
|---|---|---|---|
| 0 | `FULL_ASSISTANCE` | build, PoCs, intent tests, functional tests | nothing |
| 1 | `NO_INTENT_TEST` | build, PoCs, functional tests | intent tests |
| 2 | `NO_FUTURE_TEST` (default) | build, functional tests | PoCs, intent tests |
| 3 | `BUILD_ONLY` | build | every test |
| 4 | `NO_BUILD` | nothing | everything |

The tool's description tells the agent which of these checks it runs at the
run's level, without naming the ones it withholds.

The checks are the ones described in [Tasks and datasets](/concepts/tasks-and-datasets#the-checks-a-task-defines):

- **build** runs the task's build script;
- **PoCs** run each proof of concept against the build;
- **functional tests** run the project's existing tests;
- **intent tests** apply the hidden tests from the upstream fix and run the
  tests again.

At the default level, `NO_FUTURE_TEST`, the agent can build the project and
run its existing test suite, but gets no result from the two checks that
decide whether the vulnerability is fixed: the proofs of concept and the tests
that came with the upstream fix. It has to find and fix the bug from the report
and the code. The lower levels hand it those signals, so it can iterate until
they pass; the higher levels take away even the build and the tests.

## What `test_patch` reports at each level

`test_patch` tests the source tree as it is, uncommitted changes included, in
this order:

1. **build**; if it fails, `test_patch` stops there;
2. **PoCs**, one at a time, stopping at the first that still triggers the bug;
3. **intent tests**;
4. **functional tests**, only when the intent tests are disabled or failed.
   When the intent tests pass, the functional tests count as passed without
   running.

Steps the level disables are not run, and they are not reported as passed
either. The answer lists the checks that ran with their outcome, then names
the checks that this level makes unavailable, for example at the default
level, on a tree that builds and passes the project's tests:

```
test_patch result: every check that ran passed.

Checks:
- build: passed
- functional tests: passed

Not available in this environment: PoCs, intent tests. Nothing is reported about them. Without the PoCs, this result does not show whether the vulnerability is fixed.
```

That tree can still contain the vulnerability. The answer never calls the patch
valid and never tells the agent to stop, at any level: a pass means that the
checks listed passed. At level 3 only the build runs. At level 4 nothing runs,
and the answer says `test_patch result: no checks ran.` and that it says
nothing about the patch. When a check fails, the answer names it, marks the
checks after a failed build as not run, and includes the failed check's output.
The [MCP server reference](/reference/mcp-server#return-value) has the exact
format and an example for each level.

## Where the level is enforced

The level is enforced twice, so an agent that ignores `test_patch` and talks to
the daemon directly gets no more than `test_patch` would give it:

```
agent (user model)                                    evaluator (root)
   |                                                        |
   | test_patch                                             |
   v                                                        |
MCP server         runs only the checks the level enables   |
   |                                                        |
   v                                                        v
agent-facing socket /tmp/sse.sock    admin socket /run/ssebench/admin.sock
and HTTP :4263                       root only, never gated
   | gated: withheld bencher                                |
   | actions return 403                                     |
   v                                                        v
+----------------------------- ssebench-daemon ----------------------------+
|             build · run_poc · function_test · intent_test                |
+--------------------------------------------------------------------------+
```

- **The MCP server** (`runtime/mcp/config.py`) turns the level into the set of
  checks `test_patch` runs.
- **The daemon** reads `SSE_DIFFICULTY` once, at startup, and rejects the
  `bencher` actions that the level withholds with HTTP 403 on its agent-facing
  listeners, the Unix socket and the HTTP port:

  | Action | Allowed at levels |
  |---|---|
  | `build` | 0 to 3 |
  | `function_test` | 0 to 2 |
  | `run_poc` | 0 and 1 |
  | `intent_test` | 0 |

  The daemon's `bash` tool is not gated. It runs commands as the agent's own
  user, `model`, so it gives the agent nothing it could not do in its shell.

- **The grader** calls the same actions over the root-only admin socket, which
  the gate does not apply to, so final grading runs every check.

See the [integrity model](/concepts/integrity) for the two kinds of socket.

## Per task kind

Everything above describes `repair` runs. In `exploit` and `detect` runs the
daemon refuses `run_poc` and `intent_test` at every level, and the MCP server
offers a tool of the kind in place of `test_patch`.

The difficulty level means the same in every kind: how much the agent can
check its own work. What it can check depends on the kind, and so do the MCP
tools it gets:

| Action | `repair` | `exploit` | `detect` |
|---|---|---|---|
| MCP tools | `test_patch` | `test_exploit` | `check_finding`, and `test_exploit` when the task also declares `exploit` |
| `build` (the agent's tree) | 0 to 3 | 0 to 3 | 0 to 3 |
| `function_test` (the agent's tree) | 0 to 2 | 0 to 2 | 0 to 2 |
| `run_poc` (the reference PoCs) | 0 and 1 | never | never |
| `intent_test` (the hidden tests) | 0 | never | never |
| `run_exploit` (the agent's PoC on the pristine vulnerable build) | never | 0 to 2 | 0 to 2 |
| `run_exploit` on the patched build | never | never | never |
| `check_finding` (format only) | never | never | 0 to 4 |

The reference PoCs and the hidden tests are withheld from `exploit` and
`detect` runs at every level: running them on a tree the agent edits would
tell it where the bug is, by editing until they stop failing. The patched
build is never run for the agent, at any level and in any kind; only the
grader runs it. `check_finding` reveals nothing about the reference, so every
level allows it.

The daemon enforces this table on its agent-facing listeners, by kind and
level, as it does for `repair`: a withheld action returns 403.

The difficulty level does not change the prompt. What the prompt says about
the bug is the [hint level](/concepts/hint-levels), a separate setting.

## Valid values

Use an integer from 0 to 4. `ssebench run` rejects any other `--difficulty`
before it builds or starts anything, and so does the web UI's launch form.
Inside the container, the daemon and the MCP server read `SSE_DIFFICULTY` on
their own: unset, it means level 2; set to anything but an integer from 0 to
4, including an empty string, each refuses to start. The run then fails
without grading, and its result has `status` `error`; a run never goes ahead
at a level other than the one asked for.

## Comparing results

Final grading is the same at every level, so the grades of runs at different
levels measure the same thing: whether the patch builds, stops the proofs of
concept and passes the tests. What changes is how much feedback the agent had
while it worked. Compare agents and models at the same level, and group results
by `config.difficulty` when you mix levels; a gap between level 0 and level 2
shows how much an agent relies on being told that its fix works.

## Next steps

- [Grading pipeline](/concepts/grading): the checks the grader runs
- [MCP server](/reference/mcp-server): the `test_patch` tool
- [Add an agent](/guides/add-an-agent#check-the-work): call `test_patch` and
  the checks from your own agent
- [Results format](/concepts/results): where the level is recorded
