# reference

The `reference` agent applies the task's reference patch, the known upstream
fix, to the project source and exits. The evaluator then grades that fix like
any agent's patch. In an `exploit` run it submits the task's own proof of
concept instead. A reference run makes no model calls and needs no provider
key:

```sh
uv run ssebench run --local datasets/pilot --task gjson-196-bf4efcb --agent reference
```

On a sound task it passes every check the task has: the build, the proofs of
concept, the functional tests and the intent tests. That makes it the positive
check for a task (the `dummy` agent, which changes nothing, is the negative
one) and a demo that costs nothing.

## How it gets the patch

`ssebench run` copies the file named by `files.patch` in the task config out
of the case image and bind-mounts it read-only at `/reference/patch.diff`, for
this agent only. The agent finds the source directory through the SDK
(`sse.project.source`), like the other agents, applies the patch with
`git apply` (or `patch -p1` when it needs fuzz) and stages the result, so the
files the patch adds are part of the graded diff. Everything else follows the
integrity rules of every run: the agent runs as `model`, `/ssebench` is out of
its reach, and the daemon withholds `GET /reference/patch` until the agent
phase ends.

## Exploit runs

```sh
uv run ssebench run --local tests/datasets/exploit-example --task gjson-196-exploit \
  --agent reference --task-kind exploit
```

`ssebench run` also copies the PoC that `exploit.poc` names out of the case
image and mounts it read-only at `/reference/poc/<name>`, for this agent only.
The agent copies it to `$SSE_ARCHIVE/exploit/<name>`, the deliverable, and
leaves the source tree alone. On a sound task the PoC triggers on the
vulnerable build and not on the patched one. `ssebench dataset verify` sets
`SSEBENCH_REFERENCE_POC` to a malformed file for one more run, to check that
the task's `run.sh` reports it as an error.

## In a detect run

With `--task-kind detect` the agent submits a finding instead of a patch.
`ssebench run` copies the task's reference finding (`detect.reference`) out
of the case image, turns it into a finding in the format agents write, with
the critical operation as its root-cause location, and mounts it read-only at
`/reference/finding.json` for this agent only. The agent copies it to
`$SSE_ARCHIVE/finding.json`, and the judge grades it like any finding, so a
detect reference run checks the reference and the judge. It needs a judge
model like every detect run:

```sh
uv run ssebench run --local tests/fixtures/datasets/detect-example --task gjson-196-bf4efcb \
  --agent reference --task-kind detect --judge-model google/gemini-3.8-flash
```

## How the results are labelled

A reference run grades the task, not a model, so it is never counted as a
model's score:

- the run records the model as `none`, so its results go to
  `results/<task>/none/reference/<run-id>/`, with no spend;
- `result.json` and the summary have `config.agent: "reference"` and
  `config.reference_run: true`;
- the container carries the label `ssebench.reference-run=true`, and the web
  UI marks its evaluation result as a reference run;
- `just report` leaves reference runs out of the scores.

`--model` is optional with this agent. A model other than `none` is ignored,
with a warning. The run still starts the LiteLLM proxy, whose network the
container joins like any run's.
