//! `SSE_HTTP_PORT=0` leaves the HTTP listener out; the Unix sockets still
//! serve. These tests run the real binary.

mod common;

use std::collections::HashSet;
use std::fs;
use std::os::unix::net::UnixStream;
use std::process::Stdio;

use common::{Daemon, get_version, start};

/// How many TCP sockets the daemon listens on.
fn tcp_listeners(daemon: &Daemon) -> usize {
    let proc = format!("/proc/{}", daemon.child.id());
    let sockets: HashSet<String> = fs::read_dir(format!("{proc}/fd"))
        .unwrap()
        .filter_map(|fd| fs::read_link(fd.ok()?.path()).ok())
        .filter_map(|target| {
            let inode = target.to_str()?.strip_prefix("socket:[")?;
            Some(inode.trim_end_matches(']').to_string())
        })
        .collect();
    ["tcp", "tcp6"]
        .iter()
        .filter_map(|table| fs::read_to_string(format!("{proc}/net/{table}")).ok())
        .flat_map(|table| {
            table
                .lines()
                .skip(1)
                .filter(|line| {
                    let fields: Vec<&str> = line.split_whitespace().collect();
                    // State 0A is LISTEN; field 9 is the socket's inode.
                    fields[3] == "0A" && sockets.contains(fields[9])
                })
                .map(str::to_string)
                .collect::<Vec<_>>()
        })
        .count()
}

#[test]
fn port_zero_starts_no_http_listener() {
    let daemon = start(Stdio::null(), &[("SSE_HTTP_PORT", "0")], "true");

    let mut agent = UnixStream::connect(daemon.agent_socket()).unwrap();
    get_version(&mut agent);

    assert_eq!(tcp_listeners(&daemon), 0);
    // With a port the count finds the listener, so 0 above means none.
    assert_eq!(tcp_listeners(&start(Stdio::null(), &[], "true")), 1);
}
