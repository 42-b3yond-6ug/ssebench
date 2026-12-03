Hints files and repair interfaces for `bench/tests/test_hint_levels.py`.
`case.yaml` holds what the checks read from a task config.

The reference material is trimmed to what the checks compare the text with:
file names, hunk headers, the added declarations and the lines that use them.

- `gjson-196-bf4efcb`: its hints file is in the example task,
  `tests/datasets/example/gjson-196-bf4efcb-example`, with the pilot task's
  reference material.
- `gin-bfc8ca2`: a hints file and a repair interface for the pilot task, whose
  reference material the tests read from `datasets/pilot/gin-bfc8ca2`.
- `synthetic-ts`: a fictional TypeScript monorepo, written for these tests: a
  path traversal in an upload handler, with a made-up fix commit.
