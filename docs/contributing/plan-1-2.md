---
outline: deep
---

# Plan for 1.2

::: info Status: planned in 1.2
This page is the implementation plan for the features that the pages marked
"planned in 1.2" describe. It goes away once they have all landed. Tracking
issue: [#181](https://github.com/42-b3yond-6ug/ssebench/issues/181).
:::

SSEBench 1.2 grades the same vulnerability in three ways and with different
amounts of information, adds Node tasks and a `pi` agent, and brings two more
datasets into SSEBench's format:

- [Task kinds](/concepts/task-kinds): `repair` (today's task), `exploit` and
  `detect`;
- [Hint levels](/concepts/hint-levels): what the prompt reveals, from nothing
  to the full report;
- Node and TypeScript tasks, on a `base-generic-node` base image;
- a `pi` agent;
- the web UI for all of the above.

## Where each decision is written down

| Decision | Page |
|---|---|
| The three kinds, `--task-kind`, `kinds` in the config, what each kind needs | [Task kinds](/concepts/task-kinds) |
| Deliverables in `$SSE_ARCHIVE`, read without following links | [Task kinds](/concepts/task-kinds#deliverables-in-both-modes) |
| The strict `run.sh` exit codes for `exploit` | [Task kinds](/concepts/task-kinds#the-exit-code-contract) |
| The finding format | [Task kinds](/concepts/task-kinds#the-finding) |
| Hint levels 0 to 5, the default, tasks without hints, daemon filtering | [Hint levels](/concepts/hint-levels) |
| The hints file, its leak checks, the contract text shown at every level | [Hint levels](/concepts/hint-levels#the-hints-file) |
| Self-checks per kind and difficulty level | [Difficulty levels](/concepts/difficulty-levels#per-task-kind) |
| The prompt per kind and level | [Task prompt](/concepts/prompt#per-kind-and-hint-level) |
| Exploit and detect grading, the judge, its key and the rubric | [Grading pipeline](/concepts/grading#grading-the-other-task-kinds) |
| The status rule of every kind, in one place | [Grading pipeline](/concepts/grading#the-verdict-of-each-kind) |
| `exploit_result`, `detect_result`, new files and fields, 1.1 compatibility | [Results format](/concepts/results#results-per-task-kind) |
| The report per kind | [Results format](/concepts/results#reports) |
| What stays hidden, the judge's key, the bypass tests | [Integrity model](/concepts/integrity#task-kinds-and-hint-levels) |
| New config keys, the reference finding, new manifest fields | [Dataset manifest](/dataset/manifest#task-kinds) |
| The settled meaning of `test.sh` and `test.diff`; writing hints, exploit and detect material | [Add a task](/guides/add-a-task#hints-exploit-and-detect) |

## The pieces

Each piece is one pull request. When it lands, it removes the status boxes of
what it implemented, regenerates the reference pages it affects
(`just docs-gen`: environment variables, CLI options, daemon routes) and adds
its bypass tests to `tests/integrity/`.

| Piece | Scope | Needs |
|---|---|---|
| S1 Node support | `base-generic-node`; languages `typescript` and `javascript` in the config, the prompt, the image pipeline, `third_party.py` and CI; npm, pnpm and yarn caches in `share-build-caches.sh`; the `codex` agent's Node install on a Node base | — |
| S2 Task-kind core | `kinds`, `repair`, `exploit` and `detect` config sections and their validation; `files.upstream_test`, `notes`; `--task-kind` and `SSE_TASK_KIND` in the CLI, the backends, the daemon and the MCP server; `config.task_kind`; the result envelope with one grade object per kind; `sse.verdict` as the one status rule, used by the evaluator and, through a new dependency of `ssebench` on `ssebench-sdk`, by the CLI; lenient readers and default-omitting writers for the summary and the manifest; the prompt split into per-kind sections with `repair` unchanged; per-kind sections in `just report` | — |
| S3 Hint levels | `hints.yaml`, its validation and leak checks; `repair.interface` and its checks; `--hint-level` and `SSE_HINT_LEVEL`; the daemon's filtering of `GET /project`; the hint and interface sections of the prompt; `tasks[].hint_levels`; `config.hint_level` | S2 |
| S4 Detect and the judge | the finding contract and `check_finding`; the reference finding format, its validation, and the `code` check in `dataset verify`; the judge in `runtime/evaluator/judge/` with its rubric, prompts and calibration set; the admin routes the judge reads through (`/admin/source/{file,grep,list}`, `/admin/reference/finding`); `--judge-model`, `--judge-budget`, the judge's proxy key, `SSE_JUDGE` and `judge_spend`; the `detect` prompt; `reference` and `dummy` for `detect` | S2 |
| S5 Exploit | the daemon's `run_exploit` action (vulnerable build on agent-facing listeners, patched build on the admin socket only) and its workspace staging; `GET /admin/exploit/workspace` and the copy into `$SSE_ARCHIVE/exploit/`; `test_exploit`; the strict exit-code verdicts; `exploit.timeout`; the `exploit` prompt; `reference` and `dummy` for `exploit`, and the malformed-PoC probe in `dataset verify` | S2 |
| S6 WebUI | kind and hint level in the launch wizard and on past runs; a result card per kind, reading `status` only; the judge's levels and reasons | S4, S5 |
| S7 pi agent | `agents/pi`, with a pinned pi version, the prompt on standard input and `dialog.jsonl` | S2 |
| Datasets | the Go dataset (84 cases) and the Node dataset (34 cases) in SSEBench's format, with hints, reference findings and exploit material; then a model run on them | S1, S3, S4, S5 |

S3, S4 and S5 can go in parallel once S2 has landed: each fills its own rows of
the [prompt table](/concepts/prompt#per-kind-and-hint-level) and its own result
object. S1 is independent of all of them.

### What the container contract gains

The [container contract](/guides/extension-points) is stable, so these
additions land together with the runtime, the SDK, the agents and the docs:

| Item | Piece |
|---|---|
| `SSE_TASK_KIND`: `repair`, `exploit` or `detect` | S2 |
| `SSE_HINT_LEVEL`: 0 to 5 | S3 |
| `SSE_JUDGE`: the judge's model, key and budget, for the root evaluator only | S4 |
| `$SSE_ARCHIVE/finding.json` and `$SSE_ARCHIVE/exploit/<name>`: the deliverables | S4, S5 |
| MCP tools `check_finding` and `test_exploit` | S4, S5 |
| `GET /project` fields: `kind`, `hint_level`, `hints`, `interface`, `exploit` (`poc`, `interface`, `timeout`) | S2, S3, S5 |
| `/reference/finding.json` and `/reference/poc/<name>`, for the `reference` agent only | S4, S5 |

## Open questions

Each has a recommendation, which the pages above already follow; a different
answer changes the page it names.

1. **Levels of a task without hints.** Recommended: 0 and 5, since level 0
   needs no material and gives a whole-dataset baseline before hints exist.
   The alternative is level 5 only. ([Hint levels](/concepts/hint-levels#tasks-without-hints))
2. **Default hint level.** Recommended: 5, today's prompt, so `repair` results
   stay comparable with 1.1. A benchmark headline at level 4 or lower would
   then be an explicit choice in each report. ([Hint levels](/concepts/hint-levels))
3. **The task ID reaches the agent.** `GET /project` returns the task ID, and
   IDs such as `gjson-196-bf4efcb` carry the issue number and the fix commit's
   short hash, which undercuts levels below 5. Recommended: below level 5,
   `GET /project` returns an opaque per-run ID, and the web UI keeps reading the
   real one from the container's labels. Not yet written into the pages.
4. **Default judge model.** Recommended: none in the code; `--judge-model` or
   `SSEBENCH_JUDGE_MODEL` is required for `detect`, `models/` gets a judge
   entry, and the docs recommend the model the prototype calibrated
   (`gemini-3.8-flash`, temperature 0, seed 0). The judge should come from a
   different family than the model under test.
5. **`run.sh` in the `exploit` prompt.** Recommended: not shown; the task's
   `exploit.interface` describes how the file is run. Showing it would save
   writing that text, but some scripts reveal the harness or the binary under
   test.
6. **Strict exit codes for the Go dataset.** Recommended: the conversion
   rewrites each `run.sh` to build the PoC first (125 when it does not compile)
   and map a panic or a non-zero exit to 1, rather than the grader matching
   compile errors per language as the prototype did.
7. **Keys of the Node dataset that SSEBench lacks** (`run_exit_codes`,
   `test_note`, `patch_note`, `fidelity`, `rule_deviation`, `needs_server`,
   `server_env`, advisory and entry IDs). Recommended: prose goes to `notes`,
   advisory IDs to `third_party.json`, `run_exit_codes` becomes the `exploit`
   contract, and the server's environment goes into `exploit.interface`. Its
   scripts also use absolute paths (`cd /src/flowise/...`), which the
   conversion must change to the working directory.
8. **One hint ladder for every kind.** Recommended: yes, as the prototype
   found; per-kind text would triple the writing and make levels incomparable
   across kinds.
9. **The report's latest-run rule** now also keys on difficulty level, which
   changes how a 1.1 `repair` report counts runs at mixed difficulty levels.
   Recommended: yes; mixing them was never meaningful.
10. **Re-judging a saved run** (`ssebench judge <run-dir>`) is not in 1.2.
    Recommended: later; `finding.json` and `judge.json` keep what it needs.
11. **Hints for `pilot`.** Not in 1.2; `pilot` stays a `repair` dataset
    without hints unless someone writes them.
