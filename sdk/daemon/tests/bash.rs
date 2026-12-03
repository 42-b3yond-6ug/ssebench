//! The bash tool through the real binary: every call answers, and the shell
//! stays usable after it.

mod common;

use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::Stdio;
use std::time::Duration;

use common::start;
use serde_json::{Value, json};

/// Run `command` through the bash tool, failing instead of waiting forever.
fn bash(socket: &Path, command: &str) -> Value {
    let body = json!({ "command": command }).to_string();
    let mut conn = UnixStream::connect(socket).unwrap();
    conn.set_read_timeout(Some(Duration::from_secs(10)))
        .unwrap();
    write!(
        conn,
        "POST /tool/bash?action=execute HTTP/1.1\r\nHost: daemon\r\nConnection: close\r\n\
         Content-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    )
    .unwrap();
    let mut response = String::new();
    conn.read_to_string(&mut response)
        .unwrap_or_else(|e| panic!("{command:?} got no answer: {e}"));
    assert!(response.starts_with("HTTP/1.1 200"), "{response}");
    let (_, body) = response.split_once("\r\n\r\n").unwrap();
    serde_json::from_str(body).unwrap()
}

#[test]
fn output_without_a_final_newline_answers_and_the_shell_stays_usable() {
    let daemon = start(Stdio::null(), &[], "true");
    let socket = daemon.agent_socket();
    assert_eq!(
        bash(&socket, "printf x"),
        json!({"code": 0, "stdout": "x", "stderr": ""})
    );
    assert_eq!(
        bash(&socket, "printf e >&2; (exit 5)"),
        json!({"code": 5, "stdout": "", "stderr": "e"})
    );
    assert_eq!(
        bash(&socket, "echo next"),
        json!({"code": 0, "stdout": "next\n", "stderr": ""})
    );
}
