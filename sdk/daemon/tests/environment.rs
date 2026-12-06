//! The commands the daemon runs keep the environment the entrypoint gave it,
//! where GOMAXPROCS carries the container's CPU limit.

mod common;

use std::process::Stdio;

use common::{post, start};

#[test]
fn the_task_scripts_and_the_bash_tool_keep_gomaxprocs() {
    let daemon = start(
        Stdio::null(),
        &[("GOMAXPROCS", "3")],
        "echo \"GOMAXPROCS=[$GOMAXPROCS]\"",
    );
    let build = post(
        &daemon,
        "/tool/bencher?action=build",
        r#"{"grading": false}"#,
    );
    assert!(build.contains("GOMAXPROCS=[3]"), "{build}");
    let bash = post(
        &daemon,
        "/tool/bash?action=execute",
        r#"{"command": "echo \"GOMAXPROCS=[$GOMAXPROCS]\""}"#,
    );
    assert!(bash.contains("GOMAXPROCS=[3]"), "{bash}");
}
