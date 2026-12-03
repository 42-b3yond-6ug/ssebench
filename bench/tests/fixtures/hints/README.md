Hints files and repair interfaces for `bench/tests/test_hint_levels.py`,
converted from govuln-gym's audited annotations (`data/annotations/<case>.yaml`:
`L1` to `L4` become `class`, `file`, `function` and `issue`; `c_interface`
becomes `interface.yaml`). `case.yaml` holds what the checks read from a task
config.

The reference material is trimmed to what the checks compare the text with:
file names, hunk headers, the added declarations and the lines that use them.

- `gjson-196-bf4efcb`: its hints file is in the example task,
  `tests/datasets/example/gjson-196-bf4efcb-example`, with the pilot task's
  reference material.
- `schema-cd59f2f`: excerpts of gorilla/schema commit cd59f2f (BSD 3-Clause,
  Copyright the Gorilla web toolkit authors) and a PoC written for the task.
- `n8n-08f3320`: file names, hunk headers and a few added lines of n8n commit
  08f3320 (Sustainable Use License).
