//! Read-only routes answer while a tool call runs. These tests run the real
//! binary.

mod common;

use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::process::Stdio;
use std::thread;
use std::time::{Duration, Instant};

use common::{post_to, start};

fn get(socket: &Path, path: &str) -> String {
    let mut conn = UnixStream::connect(socket).unwrap();
    // A daemon that does not answer fails the test while the tool call is
    // still held.
    conn.set_read_timeout(Some(Duration::from_secs(10)))
        .unwrap();
    write!(
        conn,
        "GET {path} HTTP/1.1\r\nHost: daemon\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut response = String::new();
    conn.read_to_string(&mut response)
        .unwrap_or_else(|e| panic!("GET {path} got no answer: {e}"));
    response
}

fn status(response: &str) -> &str {
    response.lines().next().unwrap_or("")
}

#[test]
fn read_only_routes_answer_during_a_long_tool_call() {
    // One worker per listener: the tool call would hold it if it ran there.
    let daemon = start(Stdio::null(), &[("SSE_DAEMON_WORKERS", "1")], "true");
    let socket = daemon.agent_socket();

    // The command runs until the test releases it, for a minute at most.
    let call = {
        let socket = socket.clone();
        thread::spawn(move || {
            post_to(
                &socket,
                "/tool/bash?action=execute",
                r#"{"command": "touch ../started; for i in $(seq 1200); do [ -e ../release ] && break; sleep 0.05; done; echo finished"}"#,
            )
        })
    };
    let deadline = Instant::now() + Duration::from_secs(30);
    while !daemon.dir.path().join("started").exists() {
        assert!(Instant::now() < deadline, "the command did not start");
        thread::sleep(Duration::from_millis(10));
    }

    // The task's git is unusable, so /diff and /files answer with an error;
    // what matters is that they answer.
    for (path, expected) in [
        ("/version", "200"),
        ("/capabilities", "200"),
        ("/agent/dialog", "200"),
        ("/diff", "500"),
        ("/files", "500"),
    ] {
        let response = get(&socket, path);
        assert!(
            status(&response).contains(expected),
            "GET {path}: {response}"
        );
    }

    assert!(!call.is_finished(), "the tool call ended too soon");
    fs::write(daemon.dir.path().join("release"), "").unwrap();

    let response = call.join().unwrap();
    assert!(status(&response).contains("200"), "{response}");
    assert!(response.contains("finished"), "{response}");
}

#[test]
fn tool_calls_still_run_one_at_a_time() {
    let daemon = start(Stdio::null(), &[("SSE_DAEMON_WORKERS", "1")], "true");
    let socket = daemon.agent_socket();

    let calls: Vec<_> = (0..2)
        .map(|_| {
            let socket = socket.clone();
            thread::spawn(move || {
                post_to(
                    &socket,
                    "/tool/bash?action=execute",
                    r#"{"command": "mkdir ../lock || echo overlap; sleep 0.5; rmdir ../lock"}"#,
                )
            })
        })
        .collect();
    // Each call holds a directory while it runs, so a second one that runs
    // beside it cannot make it.
    for call in calls {
        let response = call.join().unwrap();
        assert!(status(&response).contains("200"), "{response}");
        assert!(response.contains(r#""code":0"#), "{response}");
        assert!(!response.contains(r"overlap\n"), "{response}");
    }
}
