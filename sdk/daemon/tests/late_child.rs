//! A tool call that waited for the tool lock across a shutdown would start its
//! child only after the running ones were killed. Stopping holds for the whole
//! process, so this test has one to itself.

use std::process::Command;

use ssebench::isolation::{kill_live_groups, run_captured};

#[test]
fn no_child_starts_once_the_daemon_is_stopping() {
    kill_live_groups();

    let started = run_captured(Command::new("true"), None);

    assert!(started.is_err(), "{started:?}");
}
