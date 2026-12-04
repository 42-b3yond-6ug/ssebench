---
outline: deep
---

# Upgrade a dataset to 1.2

A dataset written for SSEBench 1.0 or 1.1 runs under 1.2 unchanged, as
`repair` tasks at [hint levels](/concepts/hint-levels) 0 and 5 only. This page
is the checklist for upgrading a whole dataset so that its tasks also offer
`exploit` and `detect` ([Task kinds](/concepts/task-kinds)) and hint levels 1
to 4. [Add a task](/guides/add-a-task#hints-exploit-and-detect) explains each
piece for one task, and [Dataset manifest](/dataset/manifest#task-kinds) is the
reference for every key.

The example throughout is the pilot task `gjson-196-bf4efcb`, which is
`repair` only, and the fixture `tests/datasets/example`, a copy of it that
declares every kind.

## What you add

Each task gains:

| File | Change | For |
|---|---|---|
| `sse/test.sh`, `sse/diffs/test.diff` | reworked when they do not follow [the settled meaning](#_2-settle-the-tests) | every kind |
| `sse/hints.yaml` | new | hint levels 1 to 4 |
| `sse/run.sh` | follows the exit-code contract | `exploit` |
| the exploit interface, such as `sse/reports/poc_interface.md` | new | `exploit` |
| `sse/reference/finding.yaml` | new | `detect` |
| `sse/config.yaml` | `hints`, `kinds`, `exploit` and `detect` | all of the above |
| `Dockerfile` | a `COPY` for each new file | all of the above |

The dataset gains a new `version` in `dataset.yaml`, and a regenerated
`manifest.json` and `images.lock.json`.

The example's config adds these keys to the pilot task's:

```yaml
hints: hints.yaml
kinds: [repair, exploit, detect]
exploit:
  poc: pocs/poc.go                     # the reference PoC the agent's file stands in for
  workspace: pocs                      # support files the PoC needs: a Go module
  interface: reports/poc_interface.md  # how run.sh runs the agent's file
  timeout: 120                         # seconds per run of run.sh; default 300
detect:
  reference: reference/finding.yaml
```

and its Dockerfile adds these lines:

```dockerfile
COPY sse/hints.yaml /ssebench/hints.yaml
COPY sse/reference /ssebench/reference
```

`poc_interface.md` needs no `COPY` of its own: it is in `sse/reports/`, which
the Dockerfile copies already. Two optional keys come up during an upgrade:
`repair.interface` and `files.upstream_test`, both in
[step 2](#_2-settle-the-tests).

## 1. Validate under 1.2

```sh
uv run ssebench dataset validate <dataset>
```

1.2 checks a few things that 1.1 did not, so a 1.1 dataset can fail here
before you change anything:

- a `repair` task needs at least one check: `scripts.build`, `scripts.test`, or
  `scripts.run` with `files.poc`;
- the Dockerfile must end on the base image of the task's `language`, such as
  `base-generic-go` for Go;
- every `files.poc` entry is a plain relative path of letters, digits and
  `. _ @ + -`.

For anything else it reports, see [Add a task](/guides/add-a-task). Then grade
the dataset as it is, so that a task that was already unsound is not blamed on
the upgrade later:

```sh
uv run ssebench dataset verify --dir <dataset>
```

## 2. Settle the tests

Do this before you write hints. Below level 5 the agent no longer reads the
report, but it still reads `build.sh` and `test.sh`, so a test script that
points at the bug gives away what the hints hold back.

- **`test.sh`** runs the project's existing test suite broadly and says nothing
  about the bug: no test scoped to the vulnerable package, and no comment about
  the hidden tests.
- **`test.diff`** holds behavioural tests: the attack is refused or handled
  safely, and normal input still works. Write them for the task when
  upstream's tests check the fix's own mechanism, such as a new helper's name,
  an exact deny list or an error message. Keep upstream's tests as
  `files.upstream_test` and say why in `notes`.
- **`repair.interface`** describes the API that the hidden tests call and the
  vulnerable tree lacks. The prompt shows it at every level, so report the
  repair results of these tasks apart from the others.

See [The tests, settled](/guides/add-a-task#the-tests-settled) and
[Contract text](/concepts/hint-levels#contract-text-shown-at-every-level).

## 3. Write the hints

For each task, write `sse/hints.yaml` with the four keys `class`, `file`,
`function` and `issue`, each holding what [its level](/concepts/hint-levels#the-levels)
adds, and set `hints: hints.yaml`. Levels 0 and 5 need nothing from it.

Write `issue` yourself, from the reference patch, the PoC, the report and the
code. Describe the bug, never the remedy, and do not copy the upstream issue,
which often links the fix. `ssebench dataset validate` runs
[leak checks](/concepts/hint-levels#what-ssebench-dataset-validate-checks)
that catch quotes of the fix and the report but not paraphrases, so reread
every level.

## 4. Add `exploit`

A task can offer `exploit` when it has `scripts.build`, `scripts.run`,
`files.poc` and `files.patch`. For each one:

1. Make `run.sh` follow [the exit-code contract](/concepts/task-kinds#the-exit-code-contract):
   1 when the PoC triggers the bug, 0 when it does not, 2 when the PoC's own
   setup fails, 125 when `run.sh` cannot run it. A PoC that does not compile
   gives 125, never 1. `repair` still reads any non-zero status as "triggers",
   so one script serves both kinds.
2. Make `build.sh` and `run.sh` use their working directory, never the
   source's absolute path, and make `build.sh` build from the files it finds
   rather than from `git diff HEAD`. Grading builds the vulnerable, patched and
   decoy trees from fresh single-commit copies; see
   [Grading an exploit](/concepts/grading#grading-an-exploit).
3. Set `exploit.workspace` when the PoC needs support files, such as a Go
   module, and check that nothing in it hints at the bug.
4. Write the file that `exploit.interface` names: how `run.sh` runs the
   agent's file, the language, the working directory, and the services
   available and how to reach them. Never say where the bug is. The example's
   is `tests/datasets/example/gjson-196-bf4efcb-example/sse/reports/poc_interface.md`.
5. Add the `exploit` section and `exploit` to `kinds`.

## 5. Add `detect`

For each task, write `sse/reference/finding.yaml` in
[the reference finding format](/dataset/manifest#reference-finding), set
`detect.reference` to it, and add `detect` to `kinds`. Point the critical
operation at the defective statement, not at the line the fix adds. Copy each
location's `code` exactly from the case image's tree: `ssebench dataset
verify` fails on any difference.

## 6. Copy, regenerate and verify

1. Add a `COPY` to `/ssebench` for every new file that the Dockerfile does not
   copy already. `ssebench dataset validate` names any it misses:

   ```text
   gjson-196-bf4efcb:
     sse/config.yaml: hints: the Dockerfile puts no file of the task folder at /ssebench/hints.yaml
   ```

2. Bump `version` in `dataset.yaml`, for example from `mine-v1` to `mine-v2`;
   see [Earlier results](#earlier-results).
3. Regenerate the manifest and the images lock:

   ```sh
   uv run ssebench dataset manifest <dataset>
   uv run ssebench dataset lock <dataset>
   ```

   The lock drops every image it pinned for the old version: a run from the
   manifest pulls a case image by the new version's tag, or builds it, until
   you publish the images again with `ssebench dataset publish`. See
   [Images lock](/dataset/manifest#images-lock).
4. Validate, and check that each kind and hint level lists the tasks you expect:

   ```sh
   uv run ssebench dataset validate <dataset>
   uv run ssebench tasks list --local <dataset> --task-kind exploit
   uv run ssebench tasks list --local <dataset> --task-kind detect
   uv run ssebench tasks list --local <dataset> --hint-level 2
   ```

5. Grade every kind of every task with the `reference` and `dummy` agents:

   ```sh
   uv run ssebench dataset verify --dir <dataset> --judge-model google/gemini-3.8-flash
   ```

   [Check every kind](/guides/add-a-task#check-every-kind) has the grades to
   expect, including the malformed-PoC probe of the exit-code contract.
   `--judge-model` makes the judge grade the `reference` agent's finding of
   each `detect` task, which costs a model call per task; without it, the
   finding is only checked against the case image.
6. Read the prompt of a few tasks at a few levels. A run of the `reference`
   agent records it in `dialog.jsonl`:

   ```sh
   uv run ssebench run --local <dataset> --task <id> --agent reference --hint-level 3
   ```

## Earlier results

An upgrade changes what the agent sees and how it is graded: the hint text
appears in the prompt even at level 5, the prompt shows the reworked
`test.sh`, and the hidden tests and `run.sh` may change. Runs made before the
upgrade are therefore not comparable with runs after it.

Bumping the dataset version keeps the two apart where SSEBench tracks the
version: the manifest records it, published case images are tagged with it,
and a lock for another version is ignored. A run's summary does not record
it, and [`just report`](/concepts/results#reports) counts the latest run of
each task, model, agent, kind, hint level and difficulty level, where an
earlier run still counts until a new one replaces it. Keep earlier runs out of the results directory
you report from.
