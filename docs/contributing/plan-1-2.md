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
| S3 Hint levels | `hints.yaml`, its validation and leak checks; `repair.interface` and its checks; `--hint-level` and `SSE_HINT_LEVEL`; the daemon's filtering of `GET /project`, including the opaque task ID below level 5; the sidecar task container's name without the task ID; the web UI's task ID from the label, not the dialog; the hint and interface sections of the prompt; `tasks[].hint_levels`; `config.hint_level` | S2 |
| S4 Detect and the judge | the finding contract and `check_finding`; the reference finding format, its validation, and the `code` check in `dataset verify`; the judge in `runtime/evaluator/judge/` with its rubric, prompts and calibration set; the admin routes the judge reads through (`/admin/source/{file,grep,list}`, `/admin/reference/finding`); `--judge-model`, `--judge-budget`, the judge's proxy key, its settings file and `judge_spend`; the `detect` prompt; `reference` and `dummy` for `detect` | S2 |
| S5 Exploit | the daemon's `run_exploit` action (vulnerable build on agent-facing listeners, patched build on the admin socket only) and its workspace staging; `GET /admin/exploit/workspace` and the copy into `$SSE_ARCHIVE/exploit/`; `test_exploit`; the strict exit-code verdicts; `exploit.timeout`; the `exploit` prompt; `reference` and `dummy` for `exploit`, and the malformed-PoC probe in `dataset verify` | S2 |
| S6 WebUI | kind and hint level in the launch wizard and on past runs; a result card per kind, reading `status` only; the judge's levels and reasons | S4, S5 |
| S7 pi agent | `agents/pi`, with a pinned pi version, the prompt on standard input and `dialog.jsonl` | S2 |
| Datasets | the Go dataset (84 cases) and the Node dataset (34 cases) in SSEBench's format, with hints, reference findings and exploit material; then a model run on them | S1, S3, S4, S5 |

S3, S4 and S5 can go in parallel once S2 has landed: each fills its own rows of
the [prompt table](/concepts/prompt#per-kind-and-hint-level) and its own result
object. S1 is independent of all of them.

S2 also landed the config keys `repair.interface` and `exploit.timeout` (default
300), so that both config readers agree on the schema before S3 and S5 start;
those pieces consume the keys rather than add them. Until S3 shows
`repair.interface` in the prompt, `ssebench dataset validate` refuses it.

### What the container contract gains

The [container contract](/guides/extension-points) is stable, so these
additions land together with the runtime, the SDK, the agents and the docs:

| Item | Piece |
|---|---|
| `SSE_TASK_KIND`: `repair`, `exploit` or `detect` | S2 |
| `SSE_HINT_LEVEL`: 0 to 5 | S3 |
| `judge-settings.json` in the results directory: the judge's model, key and budget, for the root evaluator only (never an environment variable, which `docker exec` sessions inherit) | S4 |
| `$SSE_ARCHIVE/finding.json` and `$SSE_ARCHIVE/exploit/<name>`: the deliverables | S4, S5 |
| MCP tools `check_finding` and `test_exploit` | S4, S5 |
| `GET /project` fields: `kind`, `hint_level`, `hints`, `interface`, `exploit` (`poc`, `interface`, `timeout`) | S2, S3, S5 |
| `/reference/finding.json` and `/reference/poc/<name>`, for the `reference` agent only | S4, S5 |

## Decisions

The maintainers settled these choices when they reviewed the spec, and the
pages above follow them.

1. **Levels of a task without hints: 0 and 5.** Level 0 needs no material and
   gives a whole-dataset baseline before hints exist.
   ([Hint levels](/concepts/hint-levels#tasks-without-hints))
2. **Default hint level: 5**, today's prompt, so `repair` results stay
   comparable with 1.1. A report at a lower level is an explicit choice.
   ([Hint levels](/concepts/hint-levels))
3. **Below level 5 the agent gets an opaque task ID.** `GET /project` returns
   `task-` and 12 random hex digits, made by the daemon for the run, and the
   sidecar task container's name leaves the task ID out. The run directory,
   `summary.json`, the container labels and the web UI keep the real ID.
   ([The task ID](/concepts/hint-levels#the-task-id))
4. **No default judge model.** `--judge-model` or `SSEBENCH_JUDGE_MODEL` is
   required for `detect`; the docs recommend `google/gemini-3.8-flash`, run at
   temperature 0 and seed 0, from a different family than the model under
   test. ([Grading a finding](/concepts/grading#grading-a-finding))
5. **`run.sh` is not shown in the `exploit` prompt.** The task's
   `exploit.interface` describes how the file is run. It is not secret either:
   a task's `run.sh` must not give the bug away.
   ([Task kinds](/concepts/task-kinds#the-deliverable))
6. **The Go dataset's `run.sh` scripts are rewritten to the strict exit
   codes**: build the PoC first (125 when it does not compile), and map a panic
   or a non-zero exit to 1. The grader matches no compile errors per language.
7. **The Node dataset's extra keys are mapped, not added.** Prose
   (`test_note`, `patch_note`, `fidelity`, `rule_deviation`) goes to `notes`;
   advisory IDs go to `third_party.json`; `run_exit_codes` becomes the
   `exploit` contract; `needs_server` and `server_env` go into
   `exploit.interface`. Its scripts change from absolute paths
   (`cd /src/flowise/...`) to the working directory.
8. **One hint ladder for every kind.** Per-kind text would triple the writing
   and make levels incomparable across kinds.
9. **The report's latest-run rule also keys on the difficulty level**, which
   changes how a 1.1 `repair` report counts runs at mixed levels; mixing them
   was never meaningful. ([Reports](/concepts/results#reports))
10. **No re-judging command in 1.2.** `ssebench judge <run-dir>` can come
    later; `finding.json` and `judge.json` keep what it needs.
11. **`pilot` gets no hints in 1.2.** It stays a `repair` dataset without
    hints unless someone writes them.
