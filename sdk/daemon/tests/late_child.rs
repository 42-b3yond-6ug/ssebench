//! A tool call that waited for the tool lock across a shutdown starts its child
//! only after the running ones were killed. Stopping holds for the whole
//! process, so this test has one to itself.

use std::process::Command;

use ssebench::isolation::{kill_live_groups, run_captured};

#[test]
fn a_child_started_once_the_daemon_is_stopping_is_killed_at_once() {
    kill_live_groups();

    let mut child = Command::new("sh");
    child.args(["-c", "sleep 10; echo survived"]);
    let output = run_captured(child, None).unwrap();

    assert_eq!(output.code, -1, "{output:?}");
    assert_eq!(output.stdout, "");
}
