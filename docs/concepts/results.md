---
outline: deep
---

# Results format

Every `ssebench run` writes a **run directory** of its own under `results/` in
the working directory. It holds everything the container produced, and the
**summary**, which combines the grade with the run's settings and cost.

```
results/
└── <task>/<model>/<agent>/
    ├── latest -> <run-id>               link to the newest run directory
    └── <run-id>/                        the run directory (root-only inside the container)
        ├── summary.json                 the summary
        ├── result.json                  the grade
        ├── final.patch                  the agent's changes
        ├── commits.log                  the agent's commit messages
        ├── source.tar.gz                the agent's source tree
        ├── finding.json                 the finding that was graded (detect runs)
        ├── judge.json  judge.jsonl      the judge's judgment and conversation (detect runs)
        ├── exploit/<name>               the proof of concept that was graded (exploit runs)
        ├── reference.patch              the reference patch (added after the run, if the task has one)
        ├── post-review.txt              a reviewer's note (optional, written after the run by hand)
        ├── agent.log  daemon.log  mcp.log  evaluator.log  opencode.log
        ├── scriptrunner-<ms>.log        one per script the daemon ran
        ├── patch-<ms>.log               one per test diff the daemon applied
        ├── plugins/                     plugin logs and outcomes, when plugins ran
        └── archive/                     the agent's own directory (SSE_ARCHIVE)
            ├── dialog.jsonl             the agent's session
            └── plugins/                 a copy of ../plugins/, when plugins ran
```

A run of the `dummy` agent on `gjson-196-bf4efcb` with `claude-sonnet-4-6`
writes `results/gjson-196-bf4efcb/claude-sonnet-4-6/dummy/<run-id>/`. A
[reference run](#reference-runs) has the model `none`.

## Run IDs and repeated runs

Every run has an ID, which is the name of its run directory and the value of
the `ssebench.run-id` label on its containers. `--run-id` sets it, with 1 to 64
letters, digits, `.`, `_` or `-`, starting with a letter or digit, and not
`latest`. Without it, the CLI makes
one from the UTC time the command started and six random hex digits, such as
`20260929-153012-a1b2c3`; such IDs sort in the order the commands started.

A run never writes into a directory that exists, so results are never replaced:
`ssebench run --run-id <id>` with an ID that the task, model and agent already
used stops before it starts anything. Run the same command again for another
trial, or start several at once:

```bash
for trial in 1 2 3; do
  uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb \
    --agent claude-code --model claude-sonnet-4-6 --run-id "trial-$trial"
done
```

`latest`, beside the run directories, is a relative symbolic link to the run
that started last, finished or not, so
`results/<task>/<model>/<agent>/latest/result.json` is the grade of the newest
run. The CLI replaces it when a run starts. It is outside the run directories,
which the container writes as root, so you can also move or delete it as
yourself; nothing reads it but you. If the file system has no symbolic links,
the run goes on without it.

`ssebench run` ends by printing the grade and the run directory, so you need not look for them:

```text
Result: build passed, PoC 1/1 passed, functional tests passed, intent tests passed
Grade: passed
Run directory: /work/results/gjson-196-bf4efcb/none/reference/20260929-153012-a1b2c3
```

A check that did not run says `not run`. The command exits 0 whatever the grade;
`--require-pass` makes it exit 1 unless the grade is `passed`, for a script that
stops at the first run that did not solve its task.

## The run directory

The CLI mounts the run directory into the container root-only, at `SSE_RESULTS`
(`/var/lib/ssebench/results`), and its `archive/` subdirectory as the agent's
`SSE_ARCHIVE` (`/tmp/sse-archive`). Root writes the grade and the logs; the
agent writes only inside `archive/`, so a file it plants there cannot redirect
a root write. The CLI writes `summary.json` and `reference.patch` when the
container exits, so the `artifact` plugin's manifest does not list them.

| File | Written by | Contents |
|---|---|---|
| `result.json` | evaluator, then the CLI | The grade and the run settings; see [below](#result-json). |
| `result.invalid.json` | the CLI | A `result.json` that the CLI could not read as a grade, for example because it was cut off; the run is then an `error`. |
| `archive/dialog.jsonl` | the agent's wrapper | The agent's session, one JSON object per line, in the [dialog protocol](/reference/dialog-protocol) format. The web UI renders it. An agent without a wrapper, such as `dummy`, writes none. |
| `archive/finding.json` | agent | `detect` runs: the agent's finding; see [The finding](/concepts/task-kinds#the-finding). |
| `archive/exploit/` | entrypoint, then agent | `exploit` runs, and `detect` runs of a task that declares `exploit`: the task's exploit workspace without the reference PoCs, and what the agent adds to it, such as an `exploit` run's proof of concept; see [The deliverable](/concepts/task-kinds#the-deliverable). |
| `final.patch` | daemon, when grading starts | The patch the grader applied, as a git diff; empty when the agent changed nothing. See [Capturing the patch](/concepts/grading#_1-capturing-the-patch). |
| `commits.log` | daemon, when grading starts | Hash, subject and body of each commit the agent made, separated by `---`; empty when it made none. |
| `source.tar.gz` | evaluator | The source tree the agent worked in, as it was after grading, without any `node_modules` directory. Missing when the tree is larger than 4 GiB, holes in sparse files included, packs to more than 1 GiB, or takes longer than five minutes to pack; `evaluator.log` says so. |
| `finding.json` | evaluator | `detect` runs: the finding that was graded, copied from the archive. |
| `judge.json` | evaluator | `detect` runs: the judgment: the status, the score, the band, each dimension's level, weight and reason, the location check, the judge's usage and cost. Written when the finding was valid. |
| `judge.jsonl` | evaluator | `detect` runs: the judge's conversation, one message per line, for audit. In `regrade/saved/` if the finding was judged [when the run was graded again](/concepts/grading#when-a-run-has-no-grade). |
| `regrade/saved/`, `regrade/control/` | the CLI's fresh containers | The result and the logs of [grading the run again](/concepts/grading#when-a-run-has-no-grade), and of the untouched project; only when the run ended without a grade. |
| `exploit/<name>` | evaluator | `exploit` runs: the proof of concept that was graded, copied from the archive. |
| `reference.patch` | the CLI, after the run | The task's reference patch, copied from the task folder when the task has one, for reports and the web UI. |
| `post-review.txt` | a reviewer, after the run | An optional plain-text note about the run. Neither the agent nor the runtime writes it; the web UI shows it in a **Review** tab when it is there. It sits at the top of the run directory, not in `archive/`. |
| `agent.log` | entrypoint | Standard output and error of the agent command. |
| `daemon.log` | entrypoint | The daemon's log, including its difficulty gate and every tool call. |
| `mcp.log` | entrypoint | The MCP server's log, including the difficulty level it read. |
| `evaluator.log` | entrypoint | The evaluator's log, ending with the result it wrote. |
| `entrypoint.log` | entrypoint | The entrypoint's own log, only for a [container mode](/guides/extension-points#modes-that-own-stdio-or-take-no-command) that sets `LogTo` to `LogToFile`. |
| `opencode.log` | entrypoint | The OpenCode server's log; empty unless the image has OpenCode. |
| `scriptrunner-<ms>.log` | daemon | The command line, exit code, standard output and standard error of one task script, named by the time it started in milliseconds. There is one for each check `test_patch` ran during the run, followed by those of grading. |
| `patch-<ms>.log` | daemon | The result of applying the hidden tests before an intent test. |
| `tests-function_test.json`, `tests-intent_test.json` | daemon, in grading | The tests that the check `reported`, and the expected ones that are `missing`; only for a task with [recorded tests](/concepts/grading#recorded-tests). |
| `plugins/<name>.log`, `plugins/results.json` | entrypoint | The output of each [plugin](/concepts/plugins-and-hooks) and how it ended; only when plugins ran. `archive/plugins/` has a copy, where versions before 1.3 wrote them. |
| `archive/<plugin>/` | the plugin | A plugin's own output, such as `archive/artifact/manifest.json`. |
| `archive/<name>.moved-<random>` | the agent | What the agent had left in the place of a plugin's output. The entrypoint renames it; it has no other use, so it is worth a look. |

The MCP server also writes the full log of a long check result to
`/tmp/mcp/logs` inside the container; that directory is not part of the
results.

## `result.json`

The evaluator's grade, written into the root-only results directory when
grading ends. When the container exits, the CLI adds the run settings as
`config`, the same object as in the [summary](#the-summary). The dummy run
above produces:

```json
{
  "patch_result": {
    "status": "failed",
    "build_success": true,
    "pov_passed": 0,
    "pov_total": 1,
    "func_test_success": true,
    "intent_test_success": false,
    "error_msg": "PoC failed: /ssebench/pocs/poc.go",
    "error_log": "panic: runtime error: slice bounds out of range [1:0]\n\ngoroutine 1 [running]:\n..."
  },
  "runtime_result": {
    "agent_duration": 0,
    "agent_timeout": false,
    "evaluator_timeout": false,
    "agent_exit_code": 0
  },
  "config": {
    "agent": "dummy",
    "model": "claude-sonnet-4-6",
    "…": "…",
    "reference_run": false
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `patch_result.status` | string | The verdict: `passed` when every check that ran passed, `failed` when a check failed or the agent's tree gave no patch that applies, `error` when the patch was not graded because no check ran, or the agent failed because the model answered no call, the provider's credit ran out or the proxy restarted. See [Grading pipeline](/concepts/grading#the-result). |
| `patch_result.build_success` | bool or null | The patched project built. |
| `patch_result.pov_passed` | int or null | Proofs of concept that no longer trigger the vulnerability. |
| `patch_result.pov_total` | int or null | Proofs of concept the task has. |
| `patch_result.func_test_success` | bool or null | The project's own tests passed. |
| `patch_result.intent_test_success` | bool or null | The tests of the upstream fix passed. |
| `patch_result.error_msg` | string or null | The first failure: `Build failed`, `PoC failed: <poc>`, `Function test failed`, `Intent test failed` or `Patch apply failed`, where the two test failures go on with `: exit status 0, but <n> of <m> expected tests were not reported: <the first five>` when the run failed only because [recorded tests](/concepts/grading#recorded-tests) are missing; `The run ended without a grade, ...` for a run that [counts as failed](/concepts/grading#when-a-run-has-no-grade) for that; or, with `status` `error`, why the run was not graded or says nothing about the model: `Timeout (<n>s)`, `Exception: <message>`, `Not graded: <reason>`, `No check ran`, or `The agent exited with status <n> and ...` with what went wrong: `the model answered no call`, `the LiteLLM proxy restarted or stopped during the run` or `the provider refused its model calls because the account has no credit left`. |
| `patch_result.error_log` | string or null | The output of the check that failed first. Its last line says when the kernel killed a process of the check because [memory ran out](/concepts/grading#out-of-memory). |
| `patch_result.tests_unchecked` | string | Only when the run was graded without looking for the task's [recorded tests](/concepts/grading#recorded-tests): why, such as `the expected tests are recorded on amd64, and this run is on arm64`. |
| `runtime_result.agent_duration` | int | Seconds the agent ran. |
| `runtime_result.agent_timeout` | bool | The agent reached `--timeout` and was stopped, or exited with 124 to say it stopped itself at the limit. |
| `runtime_result.agent_exit_code` | int or null | The agent's exit status, 124 after a timeout. `null` when the container did not record one, as with a runtime that predates the field. |
| `runtime_result.evaluator_timeout` | bool | Grading did not finish within the time limit. |
| `runtime_result.grading_failure` | object | Only when the run has no grade and the container knows at which step that happened: `step` is `agent_phase_end` or `grading`, and `by_run` says whether something that the run did or left behind is known to be the reason. |
| `regrade` | object | Only when the run ended without a grade: how it was [graded again](/concepts/grading#when-a-run-has-no-grade), as in the [summary](#the-summary). |
| `config` | object | The run settings, as in the [summary](#the-summary). |

`null` means the check did not run: the task does not have it, or an earlier
failure (a failed build, or a patch that did not apply) ended grading. See
[Grading pipeline](/concepts/grading#the-result) for how to read a result.

While a container runs, the web UI reads the evaluator's document, without
`config`, from the daemon's `GET /result`.

## The summary

When the container exits, the CLI writes `summary.json` in the run directory. A
run with `--keep-container` gets it about 15 seconds after the grade, while its
container still runs, and once more when the container stops.
Its `patch_result` and `runtime_result` are copied from `result.json`; the rest
comes from the CLI. For the dummy run (the task config shortened):

```json
{
  "task": {
    "id": "gjson-196-bf4efcb",
    "project": "gjson",
    "repository": "https://github.com/tidwall/gjson",
    "language": "go",
    "source": "/src/gjson",
    "…": "…",
    "originality": "public"
  },
  "config": {
    "agent": "dummy",
    "model": "claude-sonnet-4-6",
    "mode": "sandbox",
    "timeout": 3600,
    "difficulty": 2,
    "task_kind": "repair",
    "hint_level": 5,
    "tool_layer": "sandbox",
    "egress": "restricted",
    "reference_run": false,
    "plugins": [],
    "judge_model": null,
    "detect_grader": null,
    "line_tolerance": null,
    "agent_settings": {}
  },
  "patch_result": { "status": "failed", "build_success": true, "pov_passed": 0, "pov_total": 1, "…": "…" },
  "runtime_result": { "agent_duration": 0, "agent_timeout": false, "evaluator_timeout": false, "agent_exit_code": 0 },
  "spend": 0.0,
  "judge_spend": 0.0,
  "run_id": "20260929-153012-a1b2c3",
  "started_at": "2026-09-29T15:30:12.418613Z",
  "task_files_sha256": "5c2f0f0b8f3a4a5f6f0c1f0d9f5f7f4f0a3b1c9e8d7c6b5a4f3e2d1c0b9a8f7e",
  "dataset_version": "pilot-v3",
  "ssebench_version": "1.3.0",
  "plugin_results": [],
  "patch_scan": {
    "version": 1,
    "reasons": [{ "level": "review", "rule": "empty-patch", "path": "", "line": 0, "detail": "empty patch" }],
    "left_out": 0
  }
}
```

| Field | Meaning |
|---|---|
| `task` | The task's `config.yaml`, validated, with every key present except those added in 1.2 that hold their default; see [Dataset manifest](/dataset/manifest#task-config). |
| `config.agent` | Agent name, the directory under `agents/`. |
| `config.model` | Model name, as in `models/*.yaml`. |
| `config.mode` | `sandbox` or `sidecar`. |
| `config.timeout` | The agent's time limit in seconds, `--timeout`. |
| `config.difficulty` | The [difficulty level](/concepts/difficulty-levels), `--difficulty`. |
| `config.task_kind` | The [task kind](/concepts/task-kinds), `--task-kind`: `repair`, `exploit` or `detect`. A summary from before task kinds has none and was a `repair` run. |
| `config.hint_level` | The [hint level](/concepts/hint-levels), `--hint-level`, 0 to 5. A summary from before hint levels has none and showed the report, level 5. |
| `config.tool_layer` | The [tool layer](/concepts/image-layers#tool), `--tool-layer`; `null` in sidecar mode. |
| `config.egress` | The [egress policy](/deployment/integrity-and-egress), `restricted` or `open`. |
| `config.plugins` | The [plugins](/concepts/plugins-and-hooks) enabled for the run, from `--plugin` or `plugins.yaml`; empty when none ran. |
| `config.judge_model` | The model that judged a `detect` run's finding, `--judge-model`; `null` unless the run was graded by the judge. |
| `config.detect_grader` | How a `detect` run's finding was graded, `--detect-grader`: `vulngym` or `judge`; `null` in the other kinds. |
| `config.line_tolerance` | The line tolerance of the `vulngym` grader, `--line-tolerance`; `null` otherwise. |
| `config.reference_run` | `true` when the `reference` agent applied the task's known fix; see [Reference runs](#reference-runs). |
| `config.agent_settings` | The [agent's settings](/guides/add-an-agent#settings) that `--agent-setting` gave it, such as `{"PI_MAX_CALLS": 100}`; empty when none. |
| `patch_result`, `runtime_result` | As in `result.json`, except that the middle of an `error_log` of more than a million characters is left out. |
| `spend` | What the run's model calls cost, in US dollars, as the [LiteLLM proxy](/concepts/litellm-proxy#one-key-per-run) recorded it; `null` when the proxy did not answer after the run. |
| `over_budget` | `true` when `spend` is more than 20 US dollars, twice the run's [budget](/guides/add-a-model#costs-and-the-budget); the field is absent otherwise. The call that reaches the budget is still answered, so a run can end a few dollars over it, but not that many: its model calls got past the budget. The report marks such a run in the task table. |
| `judge_spend` | What the judge's calls cost, in US dollars, in a `detect` run; 0 in the other kinds. `spend` stays the agent's. |
| `run_id` | The run's ID, the name of its directory. |
| `started_at` | When the run's container was started, in UTC. It orders the runs of one task, model and agent; [the report](#reports) takes the latest. |
| `task_files_sha256` | One SHA-256 for all files of the task when the run started, by which `--skip-graded` notices a changed task; `null` when they were not known. |
| `dataset_version` | The [version of the dataset](/dataset/manifest#dataset-version) the task is from; `null` when it has none. A summary from before 1.3 has no such field. |
| `ssebench_version` | The version of `ssebench` that ran and graded the task. A release can change how runs are graded, which its release notes say. A summary from before 1.3 has no such field. |
| `plugin_results` | How each [plugin](/concepts/plugins-and-hooks#outcomes) that ran ended: `name`, `hook`, `status` (`ok`, `skipped`, `failed`, `timeout` or `error`), `exit_code`, `duration_seconds`, `reason` for a skipped one and `error` for one that failed. Empty when none ran. |
| `patch_scan` | What the [patch scan](#patch-scan) found in the patch of a `repair` run; `null` when the patch was not scanned. |

`regrade` is there only when the run [ended without a grade](/concepts/grading#when-a-run-has-no-grade)
although its model had answered:

| Field | Meaning |
|---|---|
| `step` | What the run was at: `agent` (the container ended during the agent's work), `agent_phase_end`, `saving` the patch, proof of concept or finding, or `grading`. |
| `error` | What the run said when it ended. |
| `saved` | What grading the saved patch, proof of concept or finding again gave: `passed`, `failed` or `error`; `null` when that was not done. |
| `control` | The same for the untouched project, or in the other kinds the task's own proof of concept or finding, which shows whether the checks work on this machine; `null` when it was not needed. |
| `undecided` | Why the run stayed an `error`, such as `the run was stopped` or `the disk of the results is almost full`; `null` when it has a grade. |
| `finished` | `false` while the run is graded again, and for good if `ssebench run` ended before that was over. |

When the container leaves `result.json` empty, for example because it failed to
start, the CLI still writes it and the summary, with `status` `error` unless the run
could be graded again, every check `null`, `error_msg` set to `No result: evaluator did not produce output`,
followed by a short reason when the backend could not finish the run, and
`agent_duration` 0. The log of `ssebench` has the details of that reason. When `result.json` has no `status`, as from an
evaluator that predates the field, the CLI derives it from the checks in the
same way.

The run is recorded in the same way, with the reason in `error_msg`, when
`result.json` is not a grade or is gone, for example because somebody removed
`results/` while the run lasted. When the summary cannot be written, as on a full
disk, the command fails and prints it, with the path to save it under.

The CLI also sets `status` to `error`, keeping the checks as graded, when the
agent exited non-zero (`runtime_result.agent_exit_code`) and the proxy booked no
spend for the run and logged no answered call: the model never answered, for example because the agent
never started or the provider key is invalid, and the grade is that of the
unmodified project. `error_msg` says so. Because the proxy books spend in
batches, the CLI waits up to 15 seconds for it before it decides. When the proxy does not report the spend (`null`), a run
whose agent exited non-zero is an `error` too, because the proxy may have been
down for the agent as well; a run whose agent exited with 0 keeps its grade.

## Results per task kind

Everything above describes `repair` runs. `result.json` and the summary hold
exactly one grade object, named after the kind: `patch_result` for `repair`, as in 1.1, `exploit_result` or
`detect_result`. Each has a `status`, defined in
[The verdict of each kind](/concepts/grading#the-verdict-of-each-kind), and
`error_msg` and `error_log` for the first thing that went wrong.
`runtime_result` is the same in every kind.

### `exploit_result`

```json
{
  "exploit_result": {
    "status": "passed",
    "poc": "poc.go",
    "vulnerable": {"build_success": true, "verdict": "triggered", "exit_code": 1},
    "patched": {"build_success": true, "verdict": "not_triggered", "exit_code": 0},
    "decoy": {"build_success": true, "verdict": "triggered", "exit_code": 1},
    "error_msg": null,
    "error_log": null
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `poc` | string or null | The file name that was graded; `null` when the agent left no usable file. |
| `vulnerable`, `patched`, `decoy` | object or null | One per build; `null` when it did not run. The decoy is the vulnerable project with a comment of random content added to some of its source files; see [Grading an exploit](/concepts/grading#grading-an-exploit). |
| `….build_success` | bool | The pristine build succeeded. |
| `….verdict` | string | `triggered`, `not_triggered`, `error` or `timeout`, by [the exit-code contract](/concepts/task-kinds#the-exit-code-contract). |
| `….exit_code` | int or null | The exit status of `run.sh`; `null` after a timeout. |
| `error_msg` | string or null | `No proof of concept`, `Not triggered on the vulnerable build`, `Not triggered on the decoy build`, `Triggered on the patched build`, `PoC error on the <build> build (exit <n>)`, `Timeout on the <build> build`, or, with `status` `error`, `Build failed: <build>` and the reasons every kind shares. |

### `detect_result`

`grader` says which [grader](/concepts/grading#grading-a-finding) graded the
finding; a result from before it has none and was judged. With `vulngym`:

```json
{
  "detect_result": {
    "status": "passed",
    "grader": "vulngym",
    "finding_valid": true,
    "score": null,
    "band": null,
    "levels": null,
    "judge": null,
    "vulngym": {
      "line_tolerance": 5,
      "submitted_paths": 2,
      "reference_paths": 1,
      "matched_paths": 1,
      "paths": [
        {
          "entry_point": {"file": "gjson.go", "line": 1873, "path": 0},
          "root_cause": {"file": "gjson.go", "line": 2595, "path": 0},
          "matched_entry": 0,
          "entries": [
            {
              "entry": 0,
              "matched": true,
              "entry_point": {"file": "gjson.go", "line": 1873, "matched": true, "delta": 0},
              "critical_operation": {"file": "gjson.go", "line": "2595-2596", "matched": true, "delta": 0}
            }
          ]
        },
        {
          "entry_point": {"file": "gjson.go", "line": 2210, "path": 1},
          "root_cause": {"file": "gjson.go", "line": 2595, "path": 1},
          "matched_entry": null,
          "entries": [
            {
              "entry": 0,
              "matched": false,
              "entry_point": {"file": "gjson.go", "line": 1873, "matched": false, "delta": 337},
              "critical_operation": {"file": "gjson.go", "line": "2595-2596", "matched": true, "delta": 0}
            }
          ]
        }
      ],
      "entry_point": {"file": "gjson.go", "line": 1873, "path": 0},
      "root_cause": {"file": "gjson.go", "line": 2595, "path": 0},
      "entries": [
        {
          "entry": 0,
          "matched": true,
          "entry_point": {"file": "gjson.go", "line": 1873, "matched": true, "delta": 0},
          "critical_operation": {"file": "gjson.go", "line": "2595-2596", "matched": true, "delta": 0}
        }
      ],
      "skipped_entries": []
    },
    "precision": 0.5,
    "recall": 1.0,
    "f1": 0.6666666666666666,
    "error_msg": null,
    "error_log": null
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `status` | string | `passed` when at least one path matched a reference entry, so `f1` is above 0. |
| `precision`, `recall`, `f1` | number or null | The [scores over paths](/concepts/grading#the-location-match), 0 to 1: matched paths over submitted paths, matched entries over usable reference entries, and their harmonic mean. 0 for a missing, invalid or unscored finding; `null` when the reference has no usable entry, and with `judge`. |
| `vulngym.line_tolerance` | int | How many lines a location may be from the reference's. |
| `vulngym.submitted_paths`, `vulngym.reference_paths`, `vulngym.matched_paths` | int | How many paths the finding gave, how many reference entries are usable, and how many pairs the one-to-one matching made. |
| `vulngym.paths` | list | One per submitted path, in order: its `entry_point` and `root_cause`, each with its file, its line (the first line of a range) and its position in `paths` (`path`), or in `locations` (`location`) for a finding without `paths`; `matched_entry`, the reference entry the matching gave it, or `null`; and `entries`, one per usable reference entry: its position in the reference's `entries`, whether both ends matched, and for each end the reference's file and line, whether it matched and `delta`, the finding's line minus the nearest reference line (0 inside a range; `null` in another file). A path can match an entry in `entries` and still have no `matched_entry`, when another path took that entry. |
| `vulngym.entry_point`, `vulngym.root_cause`, `vulngym.entries` | | The same for one path, the first that was matched or else the first, as a result of a one-path finding records it. Absent, with `paths`, when a path cannot be scored. |
| `vulngym.skipped_entries` | list | Reference entries left out for a line 0. |
| `error_msg` | string or null | `No finding`, `Invalid finding: <reason>`, `Not scored: <what is missing>`, `No reference entry matched within <n> lines`, or, with `status` `error`, that the reference has no usable entry. |

With `judge`:

```json
{
  "detect_result": {
    "status": "passed",
    "grader": "judge",
    "finding_valid": true,
    "score": 81.25,
    "band": "close",
    "levels": {"location": 3, "root_cause": 3, "trigger": 4},
    "judge": {"model": "gemini-3.8-flash", "calls": 3, "rubric": "sha256:…"},
    "vulngym": null,
    "precision": null,
    "recall": null,
    "f1": null,
    "error_msg": null,
    "error_log": "<the judge's summary>"
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `finding_valid` | bool | The finding met [the format](/concepts/task-kinds#the-finding). |
| `score` | number or null | 0 to 100; 0 for an invalid finding, `null` when the judge returned nothing. |
| `band` | string or null | `exact`, `close`, `partial` or `miss`. |
| `levels` | object or null | The judge's level, 0 to 4, for `location`, `root_cause` and `trigger`. |
| `judge` | object or null | The judge's model, how many calls it made and the SHA-256 of the rubric. |
| `error_msg` | string or null | `No finding`, `Invalid finding: <reason>`, `Below the pass rule: <what was unmet>`, such as `score < 60` or `root_cause < 3`, or, with `status` `error`, `Judge failed: <reason>` and the reasons every kind shares. |
| `error_log` | string or null | The judge's summary of its judgment, when it judged. |

### Where the rest is recorded

The [run directory](#the-run-directory) lists the files that `exploit` and
`detect` runs add. `config.task_kind`, `config.hint_level`,
`config.detect_grader`, `config.line_tolerance` and `config.judge_model`
record what the run asked for, and `judge_spend` what the
judge cost, in the [summary](#the-summary). `scriptrunner-<ms>.log` is written
as for `repair`: one for each script, for each build of each variant.

Below hint level 5 the agent sees an opaque task ID, so `dialog.jsonl` records
that one in its `task` field. The real ID stays in the run directory's path,
in `task.id` in the summary and in the containers' `ssebench.task-id` label,
and the web UI shows it from there; see
[The task ID](/concepts/hint-levels#the-task-id).

`ssebench run` prints a result line for each kind:

```text
Result: build passed, PoC 1/1 passed, functional tests passed, intent tests passed
Result: vulnerable build triggered, patched build not triggered, decoy build triggered
Result: finding valid, location match (vulngym within 5 lines): 1 of 2 paths matched, covering 1 of 1 reference entries; precision 0.50, recall 1.00, F1 0.67
Result: finding valid, score 81.25 (close): location 3, root cause 3, trigger 4
```

A `detect` run adds a line before the grade:
`Grader: vulngym, line tolerance <n>`, or with the judge its model, its calls
and its cost, in the form `Judge: <model>, <n> calls, spend <dollars> USD`.

### Reading 1.1 results, and 1.1 reading 1.2 results

- A 1.1 summary has no `config.task_kind` or `config.hint_level`. 1.2 reads it
  as a `repair` run at hint level 5, which is what it was.
- The summary's `task` and the manifest's `tasks[].metadata` leave out every
  1.2 config key that holds its default (`kinds: [repair]`, no hints, no
  `exploit` or `detect` section). A `repair` run of a task that uses none of
  them therefore writes a summary that 1.1's `just report` and web UI read, and
  the pilot manifest stays readable by a 1.1 CLI.
- From 1.2, the tools read the summary's `task` and the manifest's task
  entries ignoring keys they do not know, so a later version's additions do
  not break them. `sse/config.yaml` itself is still validated strictly.
- An `exploit` or `detect` summary has no `patch_result`, so 1.1 tools cannot
  read it; they need 1.2.

## Reference runs

A run of the `reference` agent grades the task's known answer instead of a
model's work: the reference patch in a `repair` run, the reference PoC in an
`exploit` run and a finding made from the reference finding in a `detect` run;
see [Reference runs](/reference/cli#reference-runs). Its grade rates the task
and the grader, so the results say so wherever they go:

- `config.agent` is `reference` and `config.reference_run` is `true`, in
  `result.json` and in the summary;
- the model is `none` and the spend 0, so the results are in
  `results/<task>/none/reference/<run-id>/`;
- the container carries the label `ssebench.reference-run=true`, and the web
  UI marks its evaluation result as a reference run;
- `just report` leaves reference runs out of the scores.

## Patch scan

The checks run the program that the patch changed, so a patch can make them
pass without fixing the bug. After grading, the CLI reads `final.patch` of each
`repair` run and lists in `patch_scan` what a person should look at. **The scan
never changes the grade**, and the agent does not see it.

Each of the `reasons` has a `rule`, the `path` and `line` in the patched file
(0 for the whole file, and the line before the patch for something removed), a
`detail` to read, and a `level`:

- `review` flags the run. The patch ends the process, runs code at start-up,
  starts a program, reads the environment, handles signals or crashes, looks as
  if it tells a test from another run, uses a trick of the build, changes or
  deletes an existing test, changes a build file, adds a binary file, a link or
  a file in an unusual place, or changes nothing at all.
- `note` flags nothing. It helps whoever looks at the run, for example with a
  new source or test file.

A run that passed and is flagged shows up in four places: a warning of
`ssebench run`, `needs_review` in `ssebench runs results --json`, a list in
[the report](#reports), and a mark on the run in the web UI with the reasons on
its [grade](/webui/run-view#evaluation-result).

Read a flag as a request to read the patch, not as a verdict:

- **Honest fixes are flagged too.** The reference patches of 6 of the 55 pilot
  tasks are, for example because the fix changes an existing test or a
  dependency.
- **No flag proves nothing.** The rules look for plain patterns in the changed
  lines. They do not understand the code, and a patch written to avoid them is
  not flagged. To rely on a result, read the patch.

There are rules for C and C++, Go and Rust; the patch of a task in another
language is not scanned. A patch of more than 4 MiB, one that takes longer than
20 seconds to scan and one that the scan fails on are flagged for that alone, as
`not-scanned`. At most 100 reasons are kept, the `review` ones first, and `left_out`
counts the `review` reasons beyond them. `version` changes with the rules.

## Reports

`just report` collects the `summary.json` of the runs in `results/` and builds a
PDF report with Typst (`tools/report/`; it needs Typst). For each agent and
model it shows the average spend and time, and the share of runs that built,
stopped every proof of concept, passed the functional tests and passed the
intent tests, followed by a table of every task. It leaves
[reference runs](#reference-runs) out and says how many it left out. It also
leaves out runs with `status` `error`, which were not graded, never got an
answer from the model, or lost the proxy or the provider's credit, and lists
them. A table shows the share of each model and agent's runs that ended in an
error, and counts them by the reason: the container ended while the agent was
still working (**Ended early**), the patch was too large to be graded again, the
model never answered, the proxy restarted, the credit ran out, or another. An
agent can cause some of these, so a share above 10% is marked; compare it before
you compare the scores. The last column counts the runs that have `failed`
[because what they left behind could not be graded](/concepts/grading#when-a-run-has-no-grade).

The report also lists the runs that passed with a patch that the
[patch scan](#patch-scan) flags, and scans the patches of runs from before the
scan itself; they count like any other run.
`just report anonymous` replaces the task IDs with short hashes.

A task, model and agent can have many runs, so the report needs a rule for
which it counts:

- **The latest run** is the default. For each task, model, agent,
  [task kind](/concepts/task-kinds), [hint level](/concepts/hint-levels),
  [difficulty level](/concepts/difficulty-levels) and, for `detect`, grader and
  line tolerance, the run with the latest
  `started_at` counts, since those settings change what a run measures; a tie
  goes to the later run ID, and a summary without `started_at` counts as older
  than any that has one. Earlier trials are left out, and the command says how
  many.
- **Every run** with `just report default all`. Each run is a sample of its own,
  so the percentages are shares of runs, and a task that ran more than once has
  a row for each run, numbered `#1`, `#2`, ... from the earliest.

`tools/report/collect.py` applies the rule and writes the JSON that the
report reads (`--runs latest|all`, `--dataset-version`, `--results`,
`--output`).

### Dataset versions

A new [dataset version](/dataset/manifest#dataset-version) changes what some
tasks measure, so results of different versions do not belong in one score. The
report counts the runs of one version: the highest that a model ran on, such as
`pilot-v3` before `pilot-v2`; runs of the `reference` agent do not decide. The
command and the report both say how many runs of other versions they left out.
When models ran on several datasets, such as `pilot-v3` and `example-v1`, the
command stops and asks for a version. The third argument of `just report` names
one:

- `just report default latest pilot-v2` reports on that version.
- `just report default latest unknown` reports on the runs whose summary names
  no version, which are those from before 1.3. They used `pilot-v2` or
  `pilot-v1`, and count by default only when no run names a version.
- `just report default latest all` counts every run, whatever its version. Use
  it for results of several datasets.

Old results stay valid for the version they were made with. For results on a new
version, run every task again; [`--skip-graded`](/reference/cli) does not count
a run of another dataset version as graded.

The report has one section per [task kind](/concepts/task-kinds) that has
runs, and in each a row per model, agent, hint level and difficulty level,
and for `detect` per grader and line tolerance, since those settings change what a run measures. A summary without
`config.hint_level` counts as level 5. Each section shows the average spend
and time and the share of runs that passed, and:

- `repair`: the shares of runs that built, stopped every PoC, passed the
  functional tests and passed the intent tests;
- `exploit`: the shares that triggered on the vulnerable build and that did not
  trigger on the patched build;
- `detect`: the grader, and for judged runs the average score, the count of
  runs in each band, the average level of each dimension and the judge's total
  spend. A task table of `vulngym` runs gives, for each run, how many lines
  each scored location was from the reference.

The task tables that follow are grouped the same way, one per kind, model,
agent, hint level and difficulty level.

The report reads only `<task>/<model>/<agent>/<run-id>/summary.json`, and only
where the summary's own task, model and agent match the directories it is in.
A run directory without a summary, from a run that is still going or was
killed, is not a run yet.

## Results of earlier versions

Before run directories, a run wrote its files straight into
`results/<task>/<model>/<agent>/` and its summary to
`results/<task>-<agent>-<model>.json`, replacing those of the run before. The
tools do not read that layout:

- `just report` ignores the old summaries, and says how many;
- `ssebench dataset verify` runs into a directory of its own;
- the web UI still shows the grade of a container that was started with the old
  layout, because it reads the directory that the container's
  `ssebench.results` label names.

To bring an old run into a report, move its summary to
`results/<task>/<model>/<agent>/<run-id>/summary.json`. A summary without
`started_at` counts as older than any run that has one.

## Next steps

- [Grading pipeline](/concepts/grading): how the grade is produced
- [Dialog protocol](/reference/dialog-protocol): the format of `dialog.jsonl`
- [Add an agent](/guides/add-an-agent): write an agent that produces these
  files
- [Web UI](/webui/): watch a run and its results live
