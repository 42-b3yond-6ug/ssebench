# Fixture datasets

Datasets that the tests use, outside `datasets/` so that they are not
benchmark datasets: no catalog, report or release counts them.

| Dataset | What it proves |
|---|---|
| [`exploit-example/`](exploit-example/) | The `exploit` task kind end to end: `gjson-196-exploit`, a copy of the pilot task `gjson-196-bf4efcb` that declares `exploit`, with a `run.sh` that follows the exit-code contract (it builds the PoC first and exits 125 when it does not compile) and `reports/poc_interface.md`. Its task ID differs from the pilot's so that their images never share a name. `just verify e2e` runs it, and the integrity bypass tests use its images. |
| [`node-example/`](node-example/) | A TypeScript task on `base-generic-node`: `defu-3942bfb`, a prototype pollution in [defu](https://github.com/unjs/defu) ([GHSA-737v-mqg7-c878](https://github.com/advisories/GHSA-737v-mqg7-c878)), with pnpm and a pinned Node.js. `bench/tests/test_dataset_validate.py` validates it and `tests/agents/test_node.py` runs agents on it. |

Grade one with the reference and dummy agents as a dataset task is graded:

```sh
make -C images/base-images generic-go
uv run ssebench dataset verify --dir tests/datasets/exploit-example

make -C images/base-images generic-node
uv run ssebench dataset verify --dir tests/datasets/node-example
```

The case images clone their projects at build time. The upstream fix, the
test and the proof of concept in `exploit-example/gjson-196-exploit/sse/` are
the pilot task's, under gjson's MIT license; see
`datasets/pilot/THIRD_PARTY.md`. The upstream fix and test in
`node-example/defu-3942bfb/sse/diffs/` are defu's, under its MIT license
(Copyright (c) Pooya Parsa). The rest of the fixtures are part of SSEBench's
code.
