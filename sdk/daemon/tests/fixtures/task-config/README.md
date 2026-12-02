Task configs that both config readers must judge alike: `valid/` loads in
Python's `TaskMetadata` and in the daemon, `invalid/` is rejected by both. The
first line of each file says what it tests. `sdk/daemon/src/bench/metadata.rs`
and `bench/tests/test_task_kinds.py` read them.
