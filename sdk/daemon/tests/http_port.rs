//! `SSE_HTTP_PORT=0` leaves the HTTP listener out; the Unix sockets still
//! serve. These tests run the real binary.

mod common;

use std::fs;
use std::os::unix::net::UnixStream;
use std::process::Stdio;

use common::{get_version, start};

#[test]
fn port_zero_starts_no_http_listener() {
    let log = tempfile::NamedTempFile::new().unwrap();
    let stderr = Stdio::from(log.reopen().unwrap());
    let daemon = start(stderr, &[("SSE_HTTP_PORT", "0")], "true");

    let mut agent = UnixStream::connect(daemon.agent_socket()).unwrap();
    get_version(&mut agent);

    let text = fs::read_to_string(log.path()).unwrap();
    assert!(text.contains("no HTTP listener"), "{text}");
    assert!(!text.contains("HTTP server started"), "{text}");
}
