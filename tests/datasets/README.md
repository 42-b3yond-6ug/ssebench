# Fixture datasets

Datasets that the tests use, outside `datasets/` so that they are not
benchmark datasets: no catalog, report or release counts them.

| Dataset | What it proves |
|---|---|
| [`example/`](example/) | Every task kind and hint level on one task: `gjson-196-bf4efcb-example`, the pilot task `gjson-196-bf4efcb` with `kinds: [repair, exploit, detect]`. For `exploit`, a `run.sh` that follows the exit-code contract (it builds the PoC first and exits 125 when it does not compile) and `reports/poc_interface.md`; for `detect`, a reference finding in `reference/finding.yaml`; and a hints file, `hints.yaml`. Its task ID keeps the issue number and the fix commit, so the tests can check that no hint level below 5 reveals it, and differs from the pilot's so that their images never share a name. `just verify e2e` runs it; the prompt snapshots, the hint-level and reference-finding tests, the judge's calibration set and the integrity bypass tests use it. |
| [`node-example/`](node-example/) | A TypeScript task on `base-generic-node`: `defu-3942bfb`, a prototype pollution in [defu](https://github.com/unjs/defu) ([GHSA-737v-mqg7-c878](https://github.com/advisories/GHSA-737v-mqg7-c878)), with pnpm and a pinned Node.js. `bench/tests/test_dataset_validate.py` validates it and `tests/agents/test_node.py` runs agents on it. |
| [`java-example/`](java-example/) | A Java task on `base-generic-jvm`: `tinystore-traversal`, a path traversal in `tinystore`, a small Maven project written for this fixture, which the case image copies from the task folder. It builds with JDK 17 rather than the default JDK 21. `bench/tests/test_dataset_validate.py` validates it and `just verify e2e` grades it with the reference agent. |
| [`csharp-example/`](csharp-example/) | A C# task on `base-generic-dotnet`, with every task kind: `tinyheaders-crlf`, a header injection in `tinyheaders`, a small library with xUnit tests written for this fixture, which the case image copies from the task folder. Its `global.json` picks SDK 8 rather than the default SDK 10, and its proof of concept is a console project that builds against the tree under test. `bench/tests/test_dataset_validate.py` validates it and `just verify e2e` grades every kind with the reference and dummy agents. |
| [`python-example/`](python-example/) | A Python task on `base-generic-python`, with every task kind: `tinynotice-fields`, an externally controlled format string in `tinynotice`, a small library with pytest tests written for this fixture, which the case image copies from the task folder. The image installs the library's dependencies but not the library, which the scripts import from the tree under test, and its `run.sh` tells a proof of concept that reports a trigger from one that crashes. `bench/tests/test_dataset_validate.py` validates it and `just verify e2e` grades every kind with the reference and dummy agents. |
| [`network-example/`](network-example/) | A Go task whose proof of concept needs an address other than loopback: `tinyacl-remote`, an access check in `tinyacl`, a small library written for this fixture, which the case image copies from the task folder, that lets any private address through as if it were loopback. Its proof of concept acts as a client on another host from the container's own private address, so it can trigger only where the container has one, as an SSEBench run container and a Harbor verifier do; with loopback alone it cannot run (`run.sh` exits 125). `bench/tests/test_dataset_validate.py` validates it and the Harbor integrity tests grade it. |
| [`gradle-example/`](gradle-example/) | A Java task built with a Gradle wrapper on `base-generic-jvm`: `json-path-71a09c1`, a stack overflow in [JsonPath](https://github.com/json-path/JsonPath) ([GHSA-pfh2-hfmq-phg5](https://github.com/advisories/GHSA-pfh2-hfmq-phg5)), on the Gradle 7.4.2 that its wrapper names and JDK 17. `bench/tests/test_dataset_validate.py` validates it and `tests/agents/test_gradle.py` runs agents on it. |

Grade one with the reference and dummy agents as a dataset task is graded:

```sh
make -C images/base-images generic-go
uv run ssebench dataset verify --dir tests/datasets/example

make -C images/base-images generic-node
uv run ssebench dataset verify --dir tests/datasets/node-example

make -C images/base-images generic-jvm
uv run ssebench dataset verify --dir tests/datasets/java-example
uv run ssebench dataset verify --dir tests/datasets/gradle-example

make -C images/base-images generic-dotnet
uv run ssebench dataset verify --dir tests/datasets/csharp-example

make -C images/base-images generic-python
uv run ssebench dataset verify --dir tests/datasets/python-example

make -C images/base-images generic-go
uv run ssebench dataset verify --dir tests/datasets/network-example
```

The case images clone their projects at build time. The upstream fix, the
test and the proof of concept in `example/gjson-196-bf4efcb-example/sse/` are
the pilot task's, under gjson's MIT license; see
`datasets/pilot/THIRD_PARTY.md`. The upstream fix and test in
`node-example/defu-3942bfb/sse/diffs/` are defu's, under its MIT license
(Copyright (c) Pooya Parsa). The upstream fix and test in
`gradle-example/json-path-71a09c1/sse/diffs/` are JsonPath's, under the
Apache License 2.0. The task material in `example/` is CC BY 4.0, as
in `datasets/pilot` (`example/LICENSE`). The rest of the fixtures are part of
SSEBench's code.
