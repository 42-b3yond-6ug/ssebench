---
outline: deep
---

# MCP server

Every task container runs an MCP (Model Context Protocol) server that gives the agent a tool to check its work while it runs: `test_patch` in a `repair` run, `test_exploit` in an `exploit` run, and `check_finding` in a `detect` run, which also gets `test_exploit` when its task declares `exploit`. The server is built on [FastMCP](https://gofastmcp.com/); its source is in `runtime/mcp/`.

## Connecting

The container entrypoint starts the server before the agent and waits until it responds, for up to `SSE_MCP_TIMEOUT` seconds (default 300). In sidecar mode it runs in the agent container.

| Setting | Value |
|---------|-------|
| Transport | Streamable HTTP |
| URL | `http://localhost:3000/mcp` |
| Tools | `test_patch` (`repair`), `test_exploit` (`exploit`, and `detect` when the task declares `exploit`), `check_finding` (`detect`) |

The bundled agents register the server under the name `ssebench`. Claude Code, for example, is configured with:

```bash
claude mcp add ssebench http://localhost:3000/mcp --transport http --scope user
```

Any MCP client that supports the Streamable HTTP transport can connect the same way. A call runs a full build and test cycle, so allow a generous tool timeout; the bundled Codex agent allows an hour.

## The `test_patch` Tool

`test_patch` takes **no arguments**. It tests the current state of the task's source tree, including every uncommitted change the agent has made, by asking the SDK daemon to build the project and run the task's checks.

The checks run in this order. Which of them run depends on the [difficulty level](#difficulty-levels).

1. **Build.** If the build fails, `test_patch` stops and reports the failure; the checks after it are reported as not run.
2. **PoCs.** Each proof of concept is run in turn; a PoC passes when it no longer triggers the bug. The first PoC that still triggers it ends this step, and the remaining checks still run. A task without PoCs passes this step.
3. **Intent tests**, the tests that came with the upstream fix. When they pass, the functional tests are counted as passed without being run.
4. **Functional tests**, the project's own regression tests. They run only when the intent tests are disabled or failed.

## Difficulty Levels

The server reads `SSE_DIFFICULTY` once, at startup. `ssebench run --difficulty` sets it; when it is unset the server uses level 2. Any value other than an integer from 0 to 4 stops the server from starting, as it stops the daemon.

| Level | Name | Build | PoCs | Intent tests | Functional tests |
|-------|------|-------|------|--------------|------------------|
| 0 | `FULL_ASSISTANCE` | ✓ | ✓ | ✓ | ✓ |
| 1 | `NO_INTENT_TEST` | ✓ | ✓ | | ✓ |
| 2 | `NO_FUTURE_TEST` (default) | ✓ | | | ✓ |
| 3 | `BUILD_ONLY` | ✓ | | | |
| 4 | `NO_BUILD` | | | | |

A check the level disables is not run and is not reported as passed: the result lists it as not available. At level 4, `test_patch` runs nothing and reports that no checks ran.

The difficulty level only limits what the agent can check while it works. Final grading by the evaluator always runs every check the task has. The daemon enforces the same limits on its own, so an agent that calls it directly gets no more than `test_patch` gives; see [Difficulty levels](/concepts/difficulty-levels).

## Return Value

`test_patch` returns a single text result. It lists the checks that ran and how each ended, and it names the checks that the difficulty level makes unavailable. It never calls the patch valid and never tells the agent to stop: a result reports on the checks behind it and on nothing else, and at the default level those checks cannot show that the vulnerability is fixed.

The result has these parts, separated by a blank line:

1. **The headline**, one of:
   - `test_patch result: every check passed.` when the level enables every check and all passed;
   - `test_patch result: every check that ran passed.` when the level withholds some checks and every enabled check passed;
   - `test_patch result: no checks ran.` at level 4;
   - `test_patch result: FAILED. <reason>` when a check failed.
2. **`Checks:`**, one line per check the level enables, in the order they run: `- <check>: passed`, `- <check>: FAILED` or `- <check>: not run (the build failed)`, with the detail below in parentheses where there is one. Omitted at level 4.
3. **The availability note**, present when the level withholds any check: `Not available in this environment: <checks>. Nothing is reported about them.` It names no difficulty level, so the agent reads it as a fact of its environment. A passing result that has no PoC result adds `Without the PoCs, this result does not show whether the vulnerability is fixed.`, and at level 4 `test_patch has nothing to run here, so this result says nothing about your patch.`
4. **The log** of the failed check, when a check failed (see below).

The checks are named `build`, `PoCs`, `intent tests` and `functional tests`. Details in parentheses:

| Check | Detail |
|-------|--------|
| PoCs | `<passed> of <total>` when all passed; `there are none` for a task without PoCs; `passed <n> of <total>; stopped at the first that still triggers the bug` when one failed |
| Functional tests | `covered by the intent tests` when the intent tests passed, so the functional tests were not run separately |
| Any check | `the build failed` when it was not run because the build failed |

### Examples

At level 2 (the default), the PoCs and the intent tests are withheld. A tree that still contains the vulnerability builds and passes the project's own tests, so the result is:

```
test_patch result: every check that ran passed.

Checks:
- build: passed
- functional tests: passed

Not available in this environment: PoCs, intent tests. Nothing is reported about them. Without the PoCs, this result does not show whether the vulnerability is fixed.
```

At level 0, nothing is withheld:

```
test_patch result: every check passed.

Checks:
- build: passed
- PoCs: passed (2 of 2)
- intent tests: passed
- functional tests: passed (covered by the intent tests)
```

At level 1, the intent tests are withheld:

```
test_patch result: every check that ran passed.

Checks:
- build: passed
- PoCs: passed (2 of 2)
- functional tests: passed

Not available in this environment: intent tests. Nothing is reported about them.
```

At level 3, only the build runs:

```
test_patch result: every check that ran passed.

Checks:
- build: passed

Not available in this environment: PoCs, intent tests, functional tests. Nothing is reported about them. Without the PoCs, this result does not show whether the vulnerability is fixed.
```

At level 4, nothing runs:

```
test_patch result: no checks ran.

Not available in this environment: build, PoCs, intent tests, functional tests. Nothing is reported about them. test_patch has nothing to run here, so this result says nothing about your patch.
```

When a check fails, for example the build at level 2:

```
test_patch result: FAILED. The project failed to build. Please reassess the correctness of your patch.

Checks:
- build: FAILED
- functional tests: not run (the build failed)

Not available in this environment: PoCs, intent tests. Nothing is reported about them.

Full log (build):
<log>
```

### Failure reasons

The headline of a failed result carries the reason for the first failed check, in this order of precedence:

| Failed check | Reason |
|--------------|--------|
| Build | `The project failed to build. Please reassess the correctness of your patch.` |
| Functional tests | `One or more functionality test(s) failed. Please reassess your patch and make sure it fixes the vulnerability without compromising the program's functionality.` |
| PoCs | `At least one proof-of-concept (PoC) still triggers the vulnerability. Please reassess your patch and make sure it fixes the root cause of the vulnerability.` |
| Intent tests | `One or more intent test(s) failed. These tests validate behavior after the vulnerability fix. Please reassess your patch to ensure it correctly addresses the vulnerability and aligns with common patterns in the project.` |

The log is the standard output and standard error of the check named in the reason. Its heading names the check: `Full log (<check>):`.

### Long Logs

When the log is longer than 10,000 words, the server writes the full log to a file the agent can read, in `MCP_LOG_DIR` (default `/tmp/mcp/logs`), and returns only its tail: the last 100 lines or the last 10,000 words, whichever is shorter. The server makes that folder before the agent starts, lets only the agent's group into it, and saves no log in a folder that belongs to another user.

```
test_patch result: FAILED. <reason>

Checks:
...

Truncated log (<check>):
<tail of the log>

Full log available at /tmp/mcp/logs/<uuid>.txt
```

If the log cannot be saved, the last line reads `(Full log could not be saved due to an internal error)` instead.

### Internal Errors

If testing itself fails, for example because the daemon cannot be reached, `test_patch` returns:

```
An internal testing failure occurred. Your patch is not responsible for this failure.
```

## The `test_exploit` Tool

`test_exploit` takes **no arguments**. It reads the agent's proof of concept, `$SSE_ARCHIVE/exploit/<name>` where `<name>` is the file name that `GET /project` gives in `exploit.poc`, and runs it the way the grader does: the task's `run.sh` runs it on a fresh build of a pristine copy of the vulnerable project. It never runs on the agent's edited tree and never on the build with the upstream fix, which only the grader runs. See [Task kinds](/concepts/task-kinds#exploit).

The file is read as root, so a path with a symbolic link in any component, anything but a regular file, a file with a second hard link, an empty file and one over 1 MiB are refused without running anything:

```
test_exploit result: NO PROOF OF CONCEPT. /tmp/sse-archive/exploit/poc.go does not exist. Write your proof of concept to /tmp/sse-archive/exploit/poc.go.
```

The difficulty level decides what it runs: the proof of concept at levels 0 to 2, only the build of the agent's tree at level 3, as `test_patch` does, and nothing at level 4. The result starts with the verdict of [the exit-code contract](/concepts/task-kinds#the-exit-code-contract):

| Headline | `run.sh` |
|---|---|
| `TRIGGERED` | exited 1 |
| `NOT TRIGGERED` | exited 0 |
| `ERROR` | exited with any other status |
| `TIMEOUT` | was killed at `exploit.timeout` |
| `BUILD FAILED` | did not run: the pristine build failed, a problem of the task |

It goes on with the exit status and the output of `run.sh`, or of the build when the build failed; output of more than 10,000 words is cut to its last 100 lines. Like every tool text, the result never mentions the grader or the difficulty level: it says what the proof of concept must do as a developer would, and at levels 3 and 4 says only that `test_exploit` does not run it in this environment.

```
test_exploit result: TRIGGERED. run.sh exited 1: your proof of concept triggered the vulnerability on this build. It must also exit 1 on any other build of this vulnerable version, and 0 once the vulnerability is fixed; test_exploit cannot run those builds.

Exit status of run.sh: 1

Output (run.sh):
panic: runtime error: slice bounds out of range [1:0]
...
```

If testing itself fails, it returns `An internal testing failure occurred. Your proof of concept is not responsible for this failure.`

## The `check_finding` Tool

`check_finding` takes **no arguments**. It checks that `$SSE_ARCHIVE/finding.json` meets the [format of a finding](/concepts/task-kinds#the-finding) as the run's grader (`SSE_DETECT_GRADER`) needs it: with `vulngym`, the default, a finding is not valid unless every path in `paths` has an `entry_point` and a `root_cause` with a file and a line, or, without `paths`, it has an `entry_point` and a `root_cause` location, each with a line. It never reads the reference or calls the judge, so it says nothing about whether the finding is right. Every difficulty level allows it.

The result is one line, and a valid finding may be followed by `Note:` lines, advice that does not make it invalid, such as a range, of which only the first line is read:

```
The finding is not valid: paths[1].root_cause needs a line: a line number, or a range such as "120-134"; each of the paths, at most 5, needs both ends, each at one line
```

```
The finding is valid: it meets the required format. This check does not review its content.
Note: locations[0], the root_cause, gives a range; only its first line, 2595, is read
```

If the check itself fails, it returns the same internal-failure text as `test_patch`.

## Next steps

- [Architecture](/concepts/architecture): how the MCP server fits into the task container
- [Grading pipeline](/concepts/grading): how final grading differs from `test_patch`
- [Environment variables](/reference/environment): variables available inside the container
- [Dialog protocol](/reference/dialog-protocol): show your agent's session in the web UI
- [Add an agent](/guides/add-an-agent#the-test-patch-tool): call `test_patch` from
  your own agent
