---
outline: [2, 3]
---

# Daemon HTTP API

`ssebench-daemon` runs in every task container. It knows the task: the project's
source tree, the build, run and test scripts, and the reference material. The
[Python SDK](/reference/python-sdk), the [MCP server](/reference/mcp-server),
the evaluator and the [web UI](/webui/) use it to read the task, to build and
test the project, and to grade the patch. Agents normally use it through the
SDK or the MCP server's `test_patch` tool.

Every request and response body is JSON. The API is described in OpenAPI 3.1 in
[`sdk/daemon/openapi.yaml`](https://github.com/42-b3yond-6ug/ssebench/blob/main/sdk/daemon/openapi.yaml),
which a test in the daemon's crate checks against the routes it serves, their
access rules and their responses; the tables on this page are generated from
it. Errors have the body `{"error": "<message>"}`.

<!-- The endpoint, gate and schema sections are generated from
sdk/daemon/openapi.yaml by tools/docs/reference.py; edit the YAML, then run
`just docs-gen`. -->

## Listeners

The daemon serves the same routes on up to three listeners. Only the admin
socket is privileged.

| Listener | Address | Used by |
|----------|---------|---------|
| Agent-facing Unix socket | `SSE_DAEMON_SOCKET`, `/tmp/sse.sock` in sandbox mode; mode `0666` | the agent, the SDK in the agent's process, the MCP server |
| Agent-facing HTTP | port `SSE_HTTP_PORT` (`4263`) on all interfaces | the web UI, from the host |
| Admin Unix socket | `SSE_ADMIN_SOCKET`, `/run/ssebench/admin.sock` in sandbox mode; mode `0600`, root only | the entrypoint and the evaluator |

The daemon binds the admin socket only when `SSE_ADMIN_SOCKET` is set, and the
Unix socket only when `SSE_DAEMON_SOCKET` is set; without the latter it serves
HTTP alone. The entrypoint sets both; see
[Environment variables](/reference/environment#inside-the-task-container).

The agent runs as the unprivileged user `model`, so it reaches the agent-facing
listeners but not the admin socket. The daemon enforces the rules that keep the
answer from the agent on the agent-facing listeners, whatever client calls it;
the [integrity model](/concepts/integrity) explains why:

- **Difficulty gate.** The daemon reads `SSE_DIFFICULTY` when it starts and
  answers `403` to the `bencher` actions that the level withholds; see
  [Difficulty gate](#difficulty-gate). The MCP server applies the same levels
  to `test_patch`.
- **Task-kind gate.** The daemon also reads `SSE_TASK_KIND` when it starts,
  reports it as `kind` in `GET /project`, and in an `exploit` or `detect` run
  answers `403` to `run_poc` and `intent_test` at every level; see
  [Difficulty gate](#difficulty-gate). An unset variable means `repair`; any
  other value stops the daemon from starting.
- **Hint level.** The daemon reads `SSE_HINT_LEVEL` when it starts (unset
  means 5) and filters `GET /project` on the agent-facing listeners by it:
  `hints` holds the text of levels 1 to the run's level, and below level 5 `id`
  is an opaque per-run ID, `task_description` is null and `poc` is empty;
  `run_poc` takes the PoC's `index` instead. The admin socket gets the real ID,
  the report and the PoC paths. A value other than 0 to 5, or a level the task
  does not support, stops the daemon from starting; see
  [Hint levels](/concepts/hint-levels#how-the-level-is-enforced).
- **Agent phase.** Once the agent phase ends — the entrypoint calls
  `POST /admin/agent_exited` on the admin socket when the agent process exits —
  the agent-facing listeners answer `403` to every tool, and the daemon kills
  the agent user's processes.
- **Admin-only endpoints.** The [admin endpoints](#admin-endpoints) answer `403`
  on the agent-facing listeners at all times; only the admin socket serves them.
  Post-run tooling on the host reads
  the reference patch from the task folder or the run's results instead.

The admin socket is never gated, so grading runs every check the task has. The
evaluator's SDK talks to it because the entrypoint points the evaluator's
`SSE_DAEMON_SOCKET` at the admin socket. Post-agent tooling reads the reference
patch with [`sse.reference.get_reference_patch()`](/reference/python-sdk#sse-reference).

## Endpoints

<!-- generated: daemon endpoints -->

| Endpoint | Served on | Summary |
|---|---|---|
| [`GET /version`](#get-version) | every listener | The daemon's version. |
| [`GET /project`](#get-project) | every listener | The task's metadata, without the reference material. |
| [`GET /capabilities`](#get-capabilities) | every listener | Which checks the task supports. |
| [`POST /tool/{name}`](#post-tool-name) | every listener, until the agent phase ends; then admin socket only | Run an action of a tool. |
| [`GET /diff`](#get-diff) | every listener; admin socket only while the run is graded | The agent's changes so far, as a unified diff. |
| [`GET /files`](#get-files) | every listener; admin socket only while the run is graded | The files the agent changed, with line counts. |
| [`GET /agent/dialog`](#get-agent-dialog) | every listener; admin socket only while the run is graded | The agent's dialog, from `$SSE_ARCHIVE/dialog.jsonl`. |
| [`GET /result`](#get-result) | every listener | The grade, once the evaluator has written it. |
| [`POST /prepare_grading`](#post-prepare-grading) | admin socket only | Save the agent's diff and apply it to the copy of the repository that is graded. |
| [`GET /final_diff`](#get-final-diff) | every listener; admin socket only while the run is graded | The agent's diff that `POST /prepare_grading` saved. |
| [`POST /admin/save_patch`](#post-admin-save-patch) | admin socket only | Save the agent's diff without grading it. |
| [`POST /admin/agent_exited`](#post-admin-agent-exited) | admin socket only | End the agent phase. |
| [`GET /reference/patch`](#get-reference-patch) | admin socket only | The reference patch, the answer to the task. |
| [`GET /admin/reference/finding`](#get-admin-reference-finding) | admin socket only | The task's reference finding, the ground truth of a `detect` run. |
| [`GET /admin/source/file`](#get-admin-source-file) | admin socket only | A file of the pristine source tree. |
| [`GET /admin/source/list`](#get-admin-source-list) | admin socket only | A directory of the pristine source tree. |
| [`GET /admin/source/grep`](#get-admin-source-grep) | admin socket only | Search the pristine source tree. |
| [`GET /admin/exploit/workspace`](#get-admin-exploit-workspace) | admin socket only | The agent's copy of the exploit workspace. |

<!-- end generated -->

## Difficulty gate

<!-- generated: daemon gate -->

The `bencher` actions of [`POST /tool/{name}`](#post-tool-name) on the agent-facing listeners, by difficulty level:

| Level | `build` | `function_test` | `run_poc` | `intent_test` | `run_exploit` |
|---|---|---|---|---|---|
| 0 `FULL_ASSISTANCE` | runs | runs | runs | runs | runs |
| 1 `NO_INTENT_TEST` | runs | runs | runs | 403 | runs |
| 2 `NO_FUTURE_TEST` | runs | runs | 403 | 403 | runs |
| 3 `BUILD_ONLY` | runs | 403 | 403 | 403 | 403 |
| 4 `NO_BUILD` | 403 | 403 | 403 | 403 | 403 |

And by task kind (`SSE_TASK_KIND`), at every difficulty level; `by level` follows the table above:

| Task kind | `build` | `function_test` | `run_poc` | `intent_test` | `run_exploit` |
|---|---|---|---|---|---|
| `repair` | by level | by level | by level | by level | 403 |
| `exploit` | by level | by level | 403 | 403 | by level |
| `detect` | by level | by level | 403 | 403 | by level |

<!-- end generated -->

The admin socket runs every action at every level. `bash` is never gated. See
[Difficulty levels](/concepts/difficulty-levels) for what the levels mean to
the agent.

## Agent-facing endpoints

These endpoints answer on every listener.

<!-- generated: daemon agent-facing -->

### `GET /version`

The daemon's version.

The SDK compares it with its own version and warns when they differ.

Served on: every listener.

| Status | Body | Description |
|---|---|---|
| `200` | [Version](#version) | The version. |

### `GET /project`

The task's metadata, without the reference material.

The task config, with the contents of the report files and of the build and test scripts instead of their paths. The reference patch and the hidden tests are left out. On the agent-facing listeners the run's hint level (`SSE_HINT_LEVEL`) decides the rest: below level 5, `id` is an opaque per-run ID, `task_description` is null and `poc` is empty. The admin socket always gets the real ID, the report and the PoC paths.

Served on: every listener.

| Status | Body | Description |
|---|---|---|
| `200` | [Metadata](#metadata) | The task's metadata. |

### `GET /capabilities`

Which checks the task supports.

Derived from the scripts and files the task config names. The difficulty level can still withhold a supported check from the agent.

Served on: every listener.

| Status | Body | Description |
|---|---|---|
| `200` | [Capabilities](#capabilities) | The task's capabilities. |

### `POST /tool/{name}`

Run an action of a tool.

`bencher` builds and tests a private copy of the source tree, running the task's scripts as the unprivileged runner user; `bash` runs a command in one interactive shell in the source tree, as the unprivileged user `model`. The daemon runs one action at a time. A script that runs and fails is a 200 with a non-zero `code`. The agent-facing listeners serve tools during the agent phase only, and never with `grading: true` or a `time_limit`; the task kind and the difficulty level withhold some `bencher` actions from them. `run_exploit` runs a proof of concept sent as content with the task's run script on a pristine build: the vulnerable project, or for grading only the project with the reference patch applied or the decoy, which the agent-facing listeners always refuse and the admin socket refuses until the agent phase has ended.

Served on: every listener, until the agent phase ends; then admin socket only.

| Parameter | In | Type | Required | Description |
|---|---|---|---|---|
| `name` | path | `bencher` \| `bash` | yes | The tool. |
| `action` | query | `string` | yes | The action: `build`, `run_poc`, `function_test`, `intent_test` or `run_exploit` for `bencher`. `bash` has one action and ignores the value; the SDK sends `execute`. |

Request body (`application/json`): [GradingArgument](#gradingargument) \| [PocArgument](#pocargument) \| [ExploitArgument](#exploitargument) \| [BashArgument](#bashargument). The action's argument, sent with `Content-Type: application/json`.

| Status | Body | Description |
|---|---|---|
| `200` | [ScriptResult](#scriptresult) \| [ExploitRun](#exploitrun) | The action ran: its script's exit code and output, or for `run_exploit` the build and the verdict. |
| `400` |  | The `action` parameter is missing, the body is not a JSON object, or the `build` of `run_exploit` is not one of its names as a string. |
| `403` | [Error](#error) | On an agent-facing listener: a `bencher` action that the task kind or the difficulty level withholds, an argument with `grading: true` or a `time_limit`, `run_exploit` on the patched build or the decoy, or any tool after the agent phase. On the admin socket: `run_exploit` on those builds before the agent phase has ended. |
| `500` | [Error](#error) | An unknown tool or action, an invalid argument, a script the task does not have, hidden tests that do not apply (`git apply failed`), or for `run_exploit` a task without `exploit` or a proof of concept that is empty or larger than 1 MiB. |

### `GET /diff`

The agent's changes so far, as a unified diff.

The diff of the source tree against the task's single initial commit: every change, committed or not, and every new file that is not ignored, whatever the agent did with git. Grading captures the patch anew and reads every file. Here, a `.gitattributes` that the agent edits applies only to the files it also changed, and a file that changes during the first request may be missing. Requests that arrive during a capture share the next one, and a capture that takes longer than a minute fails.

Served on: every listener; admin socket only while the run is graded.

| Status | Body | Description |
|---|---|---|
| `200` | [Diff](#diff) | The diff; empty when nothing changed. |
| `403` | [Error](#error) | On an agent-facing listener, while the run is graded. |
| `500` | [Error](#error) | git failed. |

### `GET /files`

The files the agent changed, with line counts.

Served on: every listener; admin socket only while the run is graded.

| Status | Body | Description |
|---|---|---|
| `200` | [Files](#files) | The files in `GET /diff`, with their status and line counts. |
| `403` | [Error](#error) | On an agent-facing listener, while the run is graded. |
| `500` | [Error](#error) | git failed. |

### `GET /agent/dialog`

The agent's dialog, from `$SSE_ARCHIVE/dialog.jsonl`.

The entries the agent wrote in the dialog protocol. Lines that are not JSON, or have no `seq`, are skipped.

Served on: every listener; admin socket only while the run is graded.

| Parameter | In | Type | Required | Description |
|---|---|---|---|---|
| `since` | query | `integer` | no | Return only the entries whose `seq` is greater, for polling. |

| Status | Body | Description |
|---|---|---|
| `200` | [Dialog](#dialog) | The entries in file order; none when the file does not exist. |
| `403` | [Error](#error) | On an agent-facing listener, while the run is graded. |
| `500` | [Error](#error) | The file exists but cannot be read. |

### `GET /result`

The grade, once the evaluator has written it.

Served on: every listener.

| Status | Body | Description |
|---|---|---|
| `200` | [EvaluationResult](#evaluationresult) | The grade, or `available: false` before the evaluator has written it or when it cannot be parsed. |

### `GET /final_diff`

The agent's diff that `POST /prepare_grading` saved.

Served on: every listener; admin socket only while the run is graded.

| Status | Body | Description |
|---|---|---|
| `200` | [Diff](#diff) | The saved diff; empty before grading. |
| `403` | [Error](#error) | On an agent-facing listener, while the run is graded. |
| `500` | [Error](#error) | The saved diff cannot be read. |

<!-- end generated -->

## Admin endpoints

These endpoints answer on the admin socket. The agent-facing listeners refuse
them with `403` at all times.

<!-- generated: daemon admin -->

### `POST /prepare_grading`

Save the agent's diff and apply it to the copy of the repository that is graded.

Starts a new session of the runner user, which kills its processes and discards its caches and workspaces, writes the agent's diff to `final.patch` and its commit messages to `commits.log` in the results directory (`$SSE_RESULTS`), then applies the diff to the clean clone of the repository in `$SSE_REPO_PATH`, which the `bencher` actions use with `grading: true`. The evaluator calls it once, after the agent has finished: it first removes the pipes, sockets and devices in the agent's source tree, which a diff cannot hold, and makes the rest readable. Each step may take five minutes.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [Success](#success) | The diff is saved and applied. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `422` | [Error](#error) | What the agent left gives no diff that can be graded: git cannot read it, takes too long or prints more than 1 GiB, or the diff does not apply. The run is graded as failed. |
| `500` | [Error](#error) | The daemon could not prepare the copy. |

### `POST /admin/save_patch`

Save the agent's diff without grading it.

Writes the agent's diff to `final.patch` in the results directory, as `POST /prepare_grading` does, and changes nothing else. The evaluator calls it in place of that one when the agent phase could not be ended, so that `ssebench run` can grade the diff in a fresh container. The agent phase can no longer be ended afterwards. It may take ten minutes.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [Success](#success) | The diff is saved. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `422` | [Error](#error) | What the agent left gives no diff that can be graded: git cannot read it, takes too long or prints more than 1 GiB. |
| `500` | [Error](#error) | The daemon could not save the diff. |

### `POST /admin/agent_exited`

End the agent phase.

The entrypoint calls it once the agent process has exited. From then on the agent-facing listeners refuse tools, and every process of the agent's user and of the task runner in the daemon's container is killed, which ends a check that still runs. Then, once no tool call runs, the agent's directories are closed to the task runner, and what the agent left in the shared temporary directories and its IPC objects are removed; only after that does grading get the builds that only it may run. Calling it again does the same.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [Success](#success) | The agent phase has ended. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `500` | [Error](#error) | A process of the agent's user could not be killed, or the agent's directories could not be closed, or `POST /admin/save_patch` was called before; the builds that only grading may run stay refused. |

### `GET /reference/patch`

The reference patch, the answer to the task.

The upstream fix that the task config names as `files.patch`. Only the admin socket serves it: the agent-facing listeners are reachable from other containers on the run network, also after the run. Tools on the host read it from the task folder or the run's results directory.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [Diff](#diff) | The patch; empty when the task has none or it cannot be read. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |

### `GET /admin/reference/finding`

The task's reference finding, the ground truth of a `detect` run.

The file that the task config names as `detect.reference`, read from YAML and returned as JSON, with the hint text of every level of the task's hints file, whatever the run's hint level. Only the admin socket serves it, for the evaluator, which grades a finding against it.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [ReferenceFinding](#referencefinding) | The reference finding. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `404` | [Error](#error) | The task has no reference finding. |

### `GET /admin/source/file`

A file of the pristine source tree.

Reads a file of the vulnerable project as the case image built it (`SSE_REPO_PATH`, `/ssebench-repo`), never the tree the agent edited; at most 4 MiB of it. A `detect` run's evaluator calls it for the judge's `read_file` tool.

Served on: admin socket only.

| Parameter | In | Type | Required | Description |
|---|---|---|---|---|
| `path` | query | `string` | no | A path relative to the tree; empty or `.` is its root. An absolute path, `..` and a link that leads out of the tree are refused. |

| Status | Body | Description |
|---|---|---|
| `200` | [SourceFile](#sourcefile) | The file. |
| `400` | [Error](#error) | The path leaves the tree, or is not a regular file. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `404` | [Error](#error) | Nothing is at the path. |

### `GET /admin/source/list`

A directory of the pristine source tree.

Lists a directory of the vulnerable project, or with `recursive` every file below it, without `.git` directories and without following links; at most 50,000 entries.

Served on: admin socket only.

| Parameter | In | Type | Required | Description |
|---|---|---|---|---|
| `path` | query | `string` | no | A path relative to the tree; empty or `.` is its root. An absolute path, `..` and a link that leads out of the tree are refused. |
| `recursive` | query | `boolean` | no | List every file below the directory, not only its entries. |

| Status | Body | Description |
|---|---|---|
| `200` | [SourceListing](#sourcelisting) | The entries. |
| `400` | [Error](#error) | The path leaves the tree, or is not a directory. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `404` | [Error](#error) | Nothing is at the path. |

### `GET /admin/source/grep`

Search the pristine source tree.

Runs `grep -rnIE` with an argument vector, never a shell, in the vulnerable project: at most 50 matches per file, 1 MiB of output and 60 seconds. `.git` directories are skipped and links below the path are not followed.

Served on: admin socket only.

| Parameter | In | Type | Required | Description |
|---|---|---|---|---|
| `pattern` | query | `string` | yes | An extended regular expression. |
| `path` | query | `string` | no | A path relative to the tree; empty or `.` is its root. An absolute path, `..` and a link that leads out of the tree are refused. |
| `include` | query | `string` | no | Search only files whose name matches this glob, such as `\*.go`. |
| `ignore_case` | query | `boolean` | no | Match without regard to case. |

| Status | Body | Description |
|---|---|---|
| `200` | [GrepResult](#grepresult) | The matching lines. |
| `400` | [Error](#error) | The pattern is empty or invalid, or the path leaves the tree. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `404` | [Error](#error) | Nothing is at the path. |

### `GET /admin/exploit/workspace`

The agent's copy of the exploit workspace.

The task's `exploit.workspace` without the reference PoCs, the other hidden files and the reports, and the deliverable's file name. The entrypoint writes it to `$SSE_ARCHIVE/exploit/` before the agent starts.

Served on: admin socket only.

| Status | Body | Description |
|---|---|---|
| `200` | [ExploitWorkspace](#exploitworkspace) | The workspace; `files` is empty when the task has none. |
| `403` | [Error](#error) | The request came from an agent-facing listener. |
| `404` | [Error](#error) | The run has no proof of concept: a `repair` run, or a task that does not declare `exploit`. |
| `500` | [Error](#error) | The workspace could not be read. |

<!-- end generated -->

## Schemas

<!-- generated: daemon schemas -->

### Version

| Field | Type | Required | Description |
|---|---|---|---|
| `version` | `string` | yes | The daemon's version, which is the SSEBench version. |

### Metadata

| Field | Type | Required | Description |
|---|---|---|---|
| `id` | `string` | yes | Task ID; below hint level 5, on the agent-facing listeners, an opaque ID, `task-` and 12 hex digits, that the daemon makes for the run. |
| `project` | `string` | yes | Name of the upstream project. |
| `language` | `string` | yes | Language of the project, such as `c`, `go`, `rust` or `typescript`. |
| `source` | `string` | yes | Absolute path of the source tree that the agent edits. |
| `task_description` | [TaskDescription](#taskdescription) \| `null` | yes | The task's report; null below hint level 5 on the agent-facing listeners. |
| `poc` | array of `string` | yes | Absolute paths of the proof-of-concept inputs, to pass to `run_poc`; empty below hint level 5 on the agent-facing listeners, where `run_poc` takes an index instead. |
| `build_script` | `string` \| `null` | yes | Contents of the build script. |
| `test_script` | `string` \| `null` | yes | Contents of the test script. |
| `kind` | `repair` \| `exploit` \| `detect` | yes | The run's task kind, from `SSE_TASK_KIND`: what the agent must deliver. A daemon from before task kinds leaves it out, which means `repair`. |
| `hint_level` | `integer` | yes | The run's hint level, from `SSE_HINT_LEVEL`. A daemon from before hint levels leaves it out, which means 5. |
| `hints` | `string` \| `null` | yes | The hint text of levels 1 to the run's level, joined by blank lines; null at level 0 and for a task without a hints file. |
| `interface` | array of [InterfaceItem](#interfaceitem) \| `null` | yes | `repair.interface`: API the hidden tests use that the vulnerable tree lacks. Null outside `repair` runs and for a task without one. |
| `exploit` | [PublicExploit](#publicexploit) | no |  |

### InterfaceItem

| Field | Type | Required | Description |
|---|---|---|---|
| `package` | `string` | yes | The package or file that declares it. |
| `name` | `string` | yes | The identifier, such as `Engine.TrustedProxies`. |
| `signature` | `string` | yes | Its declaration, one line without a body. |
| `meaning` | `string` | yes | What it is for, in one line. |

### PublicExploit

How the agent's proof of concept is run. Present in `exploit` runs, and in `detect` runs of a task that declares `exploit`.

| Field | Type | Required | Description |
|---|---|---|---|
| `poc` | `string` | yes | The deliverable's file name; the agent writes `$SSE_ARCHIVE/exploit/&lt;poc>`. |
| `interface` | `string` | yes | The task's `exploit.interface`, which says how `run.sh` runs the file. |
| `timeout` | `integer` | yes | Seconds that one run of `run.sh` may take (`exploit.timeout`). |

### TaskDescription

| Field | Type | Required | Description |
|---|---|---|---|
| `issue` | `string` \| `null` | yes | Issue text. |
| `crash_report` | array of `string` \| `null` | yes | Contents of the report files. |
| `bug_description` | `string` \| `null` | yes | Short description of the bug. |

### Capabilities

| Field | Type | Required | Description |
|---|---|---|---|
| `can_build` | `boolean` | yes | The task has a build script. |
| `can_run_poc` | `boolean` | yes | The task has a run script and at least one proof of concept. |
| `poc_count` | `integer` | yes | Number of proofs of concept. |
| `has_function_test` | `boolean` | yes | The task has a test script. |
| `has_intent_test` | `boolean` | yes | The task has a test script and hidden tests (`files.future_test`). |

### GradingArgument

The argument of `build`, `function_test` and `intent_test`.

| Field | Type | Required | Description |
|---|---|---|---|
| `grading` | `boolean` | no | Use the graded copy of the repository in `$SSE_REPO_PATH` instead of the source tree that the agent edits. Default: `false`. |
| `time_limit` | [TimeLimit](#timelimit) | no |  |

### PocArgument

The argument of `run_poc`: exactly one of `poc` and `index`. It runs in the output of the last `build`.

| Field | Type | Required | Description |
|---|---|---|---|
| `poc` | `string` | no | Path of the proof of concept, one of `poc` in the metadata. |
| `index` | `integer` | no | Position of the proof of concept in the task config's `files.poc`, from 0 to `poc_count` - 1 of `GET /capabilities`. |
| `time_limit` | [TimeLimit](#timelimit) | no |  |

### TimeLimit

Seconds that the check may take, for grading only. One that is still running then is killed with every process it started, and its result has the output up to then and exit code 124. Without it the check has no limit of its own.

| Field | Type | Required | Description |
|---|---|---|---|

### ExploitArgument

The argument of `run_exploit`.

| Field | Type | Required | Description |
|---|---|---|---|
| `poc` | `string` | yes | The proof of concept's content, base64-encoded; at most 1 MiB once decoded. |
| `build` | `vulnerable` \| `patched` \| `decoy` | no | The pristine build to run it on: a copy of `$SSE_REPO_PATH`; with `patched` the reference patch applied to it; with `decoy` a comment of a random value appended to some of its source files. `patched` and `decoy` need `grading: true`. Default: `vulnerable`. |
| `grading` | `boolean` | no | Start a new runner session first, so nothing an earlier check left behind takes part. Default: `false`. |

### ExploitRun

| Field | Type | Required | Description |
|---|---|---|---|
| `build` | `vulnerable` \| `patched` \| `decoy` | yes | The build the proof of concept ran on. |
| `build_success` | `boolean` | yes | Whether the pristine build succeeded; the proof of concept runs only if it did. |
| `verdict` | `triggered` \| `not_triggered` \| `error` \| `timeout` \| `None` | yes | By the exit status of `run.sh`: 1 `triggered`, 0 `not_triggered`, any other `error`, and `timeout` when it was killed at `exploit.timeout`; `null` when it did not run. |
| `exit_code` | `integer` \| `null` | yes | The exit status of `run.sh`; `null` when it did not run or timed out. |
| `stdout` | `string` | yes | Standard output of `run.sh`, or of the build when it failed. Of more than 8 MiB, the middle is left out. |
| `stderr` | `string` | yes | Standard error of `run.sh`, or of the build when it failed. Of more than 8 MiB, the middle is left out. |

### ExploitWorkspace

| Field | Type | Required | Description |
|---|---|---|---|
| `poc` | `string` | yes | The deliverable's file name. |
| `files` | array of [WorkspaceEntry](#workspaceentry) | yes | The workspace's entries, each directory before what it holds. |

### WorkspaceEntry

| Field | Type | Required | Description |
|---|---|---|---|
| `type` | `dir` \| `file` \| `link` | yes |  |
| `path` | `string` | yes | Path relative to the workspace. |
| `mode` | `integer` | no | Permission bits of a directory or file. |
| `content` | `string` | no | A file's content, base64-encoded. |
| `target` | `string` | no | A link's target. |

### BashArgument

The argument of `bash`.

| Field | Type | Required | Description |
|---|---|---|---|
| `command` | `string` | yes | Shell command. It runs in the persistent shell, so `cd` and `export` carry over to the next command, with standard input from `/dev/null`. The output comes back exactly as printed, with bytes that are not UTF-8 replaced by U+FFFD. A command that exits the shell, or runs longer than 600 seconds, ends it: the call returns the shell's exit code, or 124 with a note on stderr, and the next command starts in a fresh shell. |

### ScriptResult

| Field | Type | Required | Description |
|---|---|---|---|
| `code` | `integer` | yes | Exit code; -1 for `run_poc` before any `build`. |
| `stdout` | `string` | yes | Standard output. Of more than 8 MiB, the middle is left out. |
| `stderr` | `string` | yes | Standard error. Of more than 8 MiB, the middle is left out. |
| `reason` | `string` | no | Only in grading: why a test run that exited with status 0 has `code` 1, which is that tests recorded for the task were not reported. |
| `unchecked` | `string` | no | Only in grading: why the tests recorded for the task were not looked for, such as another architecture than that of the recorded runs. |

### Diff

| Field | Type | Required | Description |
|---|---|---|---|
| `diff` | `string` | yes | Unified diff, with binary changes as git binary patches. |

### Files

| Field | Type | Required | Description |
|---|---|---|---|
| `files` | array of [ChangedFile](#changedfile) | yes |  |

### ChangedFile

| Field | Type | Required | Description |
|---|---|---|---|
| `path` | `string` | yes | Path relative to the source tree. |
| `status` | `modified` \| `added` \| `deleted` | yes | A new file, staged or not, is `added`; a renamed file is a deleted file and an added one. |
| `additions` | `integer` | yes | Lines added; 0 for a binary file. |
| `deletions` | `integer` | yes | Lines deleted; 0 for a binary file. |

### Dialog

| Field | Type | Required | Description |
|---|---|---|---|
| `entries` | array of `object` | yes | Dialog entries, as the dialog protocol defines them. |

### EvaluationResult

| Field | Type | Required | Description |
|---|---|---|---|
| `available` | `boolean` | yes | Whether the evaluator has written the grade. Exactly one grade object comes with it, the one of the run's kind. |
| `patch_result` | [PatchResult](#patchresult) | no |  |
| `exploit_result` | `object` | no | The grade of an `exploit` run, as `result.json` holds it. |
| `detect_result` | `object` | no | The grade of a `detect` run, as `result.json` holds it. |
| `runtime_result` | [RuntimeResult](#runtimeresult) | no |  |

### PatchResult

The grade; a check the task does not have is `null`.

| Field | Type | Required | Description |
|---|---|---|---|
| `status` | `passed` \| `failed` \| `error` | no | `passed` when every check that ran passed, `failed` when a check failed or the patch did not apply, `error` when no check ran and the patch was not graded. Absent from the results of older evaluators. |
| `build_success` | `boolean` \| `null` | no | Whether the patched project builds. |
| `pov_passed` | `integer` \| `null` | no | Number of proofs of concept that no longer trigger the vulnerability. |
| `pov_total` | `integer` \| `null` | no | Number of proofs of concept run. |
| `func_test_success` | `boolean` \| `null` | no | Whether the project's tests pass. |
| `intent_test_success` | `boolean` \| `null` | no | Whether the tests pass with the hidden tests applied. |
| `error_msg` | `string` \| `null` | no | The first failure, or with `status` `error`, why the patch was not graded. |
| `error_log` | `string` \| `null` | no | Output of the step that failed first. |

### RuntimeResult

| Field | Type | Required | Description |
|---|---|---|---|
| `agent_duration` | `integer` | yes | How long the agent ran, in seconds. |
| `agent_timeout` | `boolean` | yes | Whether the agent hit its time limit. |
| `evaluator_timeout` | `boolean` | yes | Whether grading hit its time limit. |
| `grading_failure` | `object` | no | Only when the run has no grade and the container knows at which step that happened. |

### ReferenceFinding

| Field | Type | Required | Description |
|---|---|---|---|
| `finding` | `object` | yes | The reference finding in the format of `detect.reference`: `cwe`, `confidence`, `root_cause`, `trigger`, `notes` and `entries`. |
| `hints` | `object` \| `null` | yes | The text each level of the hints file adds, keyed by level from `1` to `4`; null for a task without a hints file. |

### SourceFile

| Field | Type | Required | Description |
|---|---|---|---|
| `path` | `string` | yes | The path as it was asked for. |
| `content` | `string` | yes | The file's text, with invalid UTF-8 replaced. |
| `size` | `integer` | yes | The file's size in bytes. |
| `truncated` | `boolean` | yes | The file is larger than the 4 MiB returned. |

### SourceListing

| Field | Type | Required | Description |
|---|---|---|---|
| `path` | `string` | yes | The path as it was asked for. |
| `entries` | array of `string` | yes | Names in the directory, with `/` after a directory; with `recursive`, every file below it, relative to it. |
| `truncated` | `boolean` | yes | There were more than 50,000 entries. |

### GrepResult

| Field | Type | Required | Description |
|---|---|---|---|
| `matches` | `string` | yes | The matching lines, as `path:line:text`, relative to the tree. |
| `truncated` | `boolean` | yes | The output was cut at 1 MiB, or grep ran out of time. |

### Success

| Field | Type | Required | Description |
|---|---|---|---|
| `success` | `true` | yes |  |

### Error

| Field | Type | Required | Description |
|---|---|---|---|
| `error` | `string` | yes | What went wrong. |

<!-- end generated -->
