# detect-example

A test fixture for the `detect` task kind: the pilot task `gjson-196-bf4efcb`
with `kinds: [repair, detect]` and a reference finding in
`sse/reference/finding.yaml`, converted from the govuln-gym annotation of the
same case. It is not a benchmark dataset; it exists so that the detect grader,
its judge and `ssebench dataset verify` can be run end to end:

```sh
uv run ssebench dataset verify --dataset tests/fixtures/datasets/detect-example gjson-196-bf4efcb
uv run ssebench run --local tests/fixtures/datasets/detect-example --task gjson-196-bf4efcb \
  --agent reference --task-kind detect --judge-model google/gemini-3.8-flash
```

Task material is CC BY 4.0, as in `datasets/pilot`; the upstream code keeps its
own license.
