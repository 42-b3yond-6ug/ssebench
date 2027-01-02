//! What the agent left is not served to the code under test while the run is
//! graded. These tests run the real binary.

mod common;

use std::fs;
use std::io::{Read, Write};
use std::net::TcpStream;
use std::os::unix::net::UnixStream;
use std::process::Stdio;

use common::{post_to, start};
use tempfile::TempDir;

const LEFT_BY_THE_AGENT: [&str; 4] = ["/diff", "/files", "/agent/dialog", "/final_diff"];

fn status<S: Read + Write>(mut stream: S, path: &str) -> String {
    write!(
        stream,
        "GET {path} HTTP/1.1\r\nHost: daemon\r\nConnection: close\r\n\r\n"
    )
    .unwrap();
    let mut response = String::new();
    stream.read_to_string(&mut response).unwrap();
    response.split_whitespace().nth(1).unwrap().to_string()
}

#[test]
fn what_the_agent_left_is_held_back_until_there_is_a_grade() {
    let (archive, results) = (TempDir::new().unwrap(), TempDir::new().unwrap());
    let daemon = start(
        Stdio::null(),
        &[
            ("SSE_ARCHIVE", archive.path().to_str().unwrap()),
            ("SSE_RESULTS", results.path().to_str().unwrap()),
        ],
        "true",
    );
    let refused = || {
        LEFT_BY_THE_AGENT.map(|path| {
            let socket = UnixStream::connect(daemon.agent_socket()).unwrap();
            let http = TcpStream::connect(("127.0.0.1", daemon.http_port)).unwrap();
            let admin = UnixStream::connect(daemon.admin_socket()).unwrap();
            assert_ne!(status(admin, path), "403", "{path} on the admin socket");
            [status(socket, path), status(http, path)].map(|status| status == "403")
        })
    };

    assert_eq!(refused(), [[false; 2]; 4], "while the agent works");
    let exited = post_to(&daemon.admin_socket(), "/admin/agent_exited", "{}");
    assert!(exited.starts_with("HTTP/1.1 200"), "{exited}");
    assert_eq!(refused(), [[true; 2]; 4], "before there is a result");
    fs::write(results.path().join("result.json"), "").unwrap();
    assert_eq!(refused(), [[true; 2]; 4], "before the grade is written");
    fs::write(results.path().join("result.json"), "{}").unwrap();
    assert_eq!(refused(), [[false; 2]; 4], "once there is a grade");
}
