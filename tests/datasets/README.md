# Fixture datasets

Datasets that the tests use, outside `datasets/` so that they are not
benchmark datasets: no catalog, report or release counts them.

| Dataset | What it proves |
|---|---|
| [`example/`](example/) | Every task kind and hint level on one task: `gjson-196-bf4efcb-example`, the pilot task `gjson-196-bf4efcb` with `kinds: [repair, exploit, detect]`. For `exploit`, a `run.sh` that follows the exit-code contract (it builds the PoC first and exits 125 when it does not compile) and `reports/poc_interface.md`; for `detect`, a reference finding in `reference/finding.yaml`; and a hints file, `hints.yaml`. Its task ID keeps the issue number and the fix commit, so the tests can check that no hint level below 5 reveals it, and differs from the pilot's so that their images never share a name. `just verify e2e` runs it; the prompt snapshots, the hint-level and reference-finding tests, the judge's calibration set and the integrity bypass tests use it. |
| [`node-example/`](node-example/) | A TypeScript task on `base-generic-node`: `defu-3942bfb`, a prototype pollution in [defu](https://github.com/unjs/defu) ([GHSA-737v-mqg7-c878](https://github.com/advisories/GHSA-737v-mqg7-c878)), with pnpm and a pinned Node.js. `bench/tests/test_dataset_validate.py` validates it and `tests/agents/test_node.py` runs agents on it. |
| [`java-example/`](java-example/) | A Java task on `base-generic-jvm`: `json-smart-5b3205d`, a stack overflow on deeply nested input in [json-smart](https://github.com/netplex/json-smart-v2) ([CVE-2023-1370](https://nvd.nist.gov/vuln/detail/CVE-2023-1370)), built with Maven on JDK 8 rather than the default JDK 21. `bench/tests/test_dataset_validate.py` validates it and `just verify e2e` grades it with the reference agent. |

Grade one with the reference and dummy agents as a dataset task is graded:

```sh
make -C images/base-images generic-go
uv run ssebench dataset verify --dir tests/datasets/example

make -C images/base-images generic-node
uv run ssebench dataset verify --dir tests/datasets/node-example

make -C images/base-images generic-jvm
uv run ssebench dataset verify --dir tests/datasets/java-example
```

The case images clone their projects at build time. The upstream fix, the
test and the proof of concept in `example/gjson-196-bf4efcb-example/sse/` are
the pilot task's, under gjson's MIT license; see
`datasets/pilot/THIRD_PARTY.md`. The upstream fix and test in
`node-example/defu-3942bfb/sse/diffs/` are defu's, under its MIT license
(Copyright (c) Pooya Parsa). The upstream fix and test in
`java-example/json-smart-5b3205d/sse/diffs/` are json-smart's, under its
Apache License 2.0; the reference patch keeps the fix's changes to the parser
and leaves out its reformatting. The task material in `example/` is CC BY 4.0, as
in `datasets/pilot` (`example/LICENSE`). The rest of the fixtures are part of
SSEBench's code.
