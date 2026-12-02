# Test dataset: hints

One task for the tests of [hint levels](../../../docs/concepts/hint-levels.md):
`gjson-196-bf4efcb-hints` is the pilot task `gjson-196-bf4efcb` with a hints
file, converted from govuln-gym's audited annotation of that case. Its ID keeps
the issue number and the fix commit, so the tests can check that no level below
5 lets the agent learn it.

It is not a dataset to benchmark with. `sdk/python/tests/test_prompt.py`
snapshots its prompt at every level, `bench/tests/test_hint_levels.py`
validates it, and `tests/integrity/` runs the hint-level bypass checks on its
images, which one run builds:

```sh
uv run ssebench run --local tests/datasets/hints --task gjson-196-bf4efcb-hints --agent reference
```
