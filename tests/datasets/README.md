# Fixture datasets

Datasets that the tests use, outside `datasets/` so that they are not
benchmark datasets: no catalog, report or release counts them.

| Dataset | What it proves |
|---|---|
| [`node-example/`](node-example/) | A TypeScript task on `base-generic-node`: `defu-3942bfb`, a prototype pollution in [defu](https://github.com/unjs/defu) ([GHSA-737v-mqg7-c878](https://github.com/advisories/GHSA-737v-mqg7-c878)), with pnpm and a pinned Node.js. `bench/tests/test_dataset_validate.py` validates it and `tests/agents/test_node.py` runs agents on it. |

Grade it with the reference and dummy agents as a dataset task is graded:

```sh
make -C images/base-images generic-node
uv run ssebench dataset verify --dir tests/datasets/node-example
```

The case image clones defu at build time. The upstream fix and test in
`defu-3942bfb/sse/diffs/` are defu's, under its MIT license (Copyright (c)
Pooya Parsa); the rest of the fixture is part of SSEBench's code.
