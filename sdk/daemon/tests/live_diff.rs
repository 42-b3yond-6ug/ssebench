//! What is graded never depends on the index that the live diff keeps.

mod common;

use std::fs;
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::Duration;

use common::{Daemon, get, post_to, start};
use tempfile::TempDir;

fn git(dir: &Path, args: &[&str], index: Option<&Path>) {
    let mut cmd = Command::new("git");
    cmd.args(["-c", "user.name=t", "-c", "user.email=t@example.org"])
        .args(["-c", "commit.gpgsign=false"])
        .args(args)
        .current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1");
    if let Some(index) = index {
        cmd.env("GIT_INDEX_FILE", index);
    }
    assert!(cmd.status().unwrap().success(), "git {args:?}");
}

/// The index the daemon keeps below `tmp`.
fn kept_index(tmp: &Path) -> Option<PathBuf> {
    fs::read_dir(tmp)
        .unwrap()
        .map(|e| e.unwrap().path().join("index"))
        .find(|p| p.exists())
}

/// The git processes that the daemon runs.
fn git_children(daemon: &Daemon) -> usize {
    let parent = format!(" {} ", daemon.child.id());
    fs::read_dir("/proc")
        .unwrap()
        .filter_map(|e| fs::read_to_string(e.unwrap().path().join("stat")).ok())
        // "<pid> (git) <state> <parent> ..."
        .filter(|stat| {
            stat.split_once(" (git) ")
                .is_some_and(|(_, rest)| rest[1..].starts_with(&parent))
        })
        .count()
}

/// A daemon whose task is the repository `src`, with a clean copy in `repo`
/// for grading, and its temporary files in `tmp`.
fn start_task(task: &Path) -> Daemon {
    let path = |name: &str| task.join(name);
    for dir in ["src", "tmp", "results"] {
        fs::create_dir(path(dir)).unwrap();
    }
    fs::write(path("src/main.c"), "int buggy;\n").unwrap();
    fs::write(path("patch.diff"), "--- a/f\n+++ b/f\n").unwrap();
    fs::write(
        path("config.yaml"),
        format!(
            "id: live\nproject: live\nlanguage: c\nsource: {}\n\
             task_description:\n  bug_description: test\n\
             scripts: {{}}\nfiles:\n  patch: patch.diff\n",
            path("src").display()
        ),
    )
    .unwrap();
    git(&path("src"), &["init", "-q"], None);
    git(&path("src"), &["add", "-A"], None);
    git(&path("src"), &["commit", "-qm", "buggy commit"], None);
    git(task, &["clone", "-q", "src", "repo"], None);

    start(
        Stdio::null(),
        &[
            ("SSE_BENCH_PATH", task.to_str().unwrap()),
            ("SSE_REPO_PATH", path("repo").to_str().unwrap()),
            ("SSE_RESULTS", path("results").to_str().unwrap()),
            ("TMPDIR", path("tmp").to_str().unwrap()),
        ],
        "true",
    )
}

#[test]
fn grading_sees_a_change_that_a_wrong_index_hides() {
    let task = TempDir::new().unwrap();
    let path = |name: &str| task.path().join(name);
    let daemon = start_task(task.path());
    assert_eq!(kept_index(&path("tmp")), None, "an unwatched run made it");
    fs::write(path("src/main.c"), "int fixed;\n").unwrap();
    assert!(get(&daemon.agent_socket(), "/diff").contains("int fixed;"));
    let index = kept_index(&path("tmp")).expect("the daemon kept no index");
    assert!(get(&daemon.agent_socket(), "/files").contains("main.c"));

    // An index that claims that the file did not change.
    git(
        &path("src"),
        &["update-index", "--assume-unchanged", "main.c"],
        Some(&index),
    );
    let live = get(&daemon.agent_socket(), "/diff");
    assert!(live.contains(r#"{"diff":""}"#), "{live}");

    let graded = post_to(&daemon.admin_socket(), "/prepare_grading", "{}");
    assert!(graded.contains(r#"{"success":true}"#), "{graded}");
    let patch = fs::read_to_string(path("results/final.patch")).unwrap();
    assert!(patch.contains("+int fixed;"), "{patch}");
    assert_eq!(
        fs::read_to_string(path("repo/main.c")).unwrap(),
        "int fixed;\n"
    );
}

/// A run whose agent phase could not be ended is graded in another container.
#[test]
fn a_patch_can_be_saved_without_grading_it() {
    let task = TempDir::new().unwrap();
    let path = |name: &str| task.path().join(name);
    let daemon = start_task(task.path());
    fs::write(path("src/main.c"), "int fixed;\n").unwrap();

    let refused = post_to(&daemon.agent_socket(), "/admin/save_patch", "{}");
    assert!(refused.starts_with("HTTP/1.1 403"), "{refused}");
    assert!(!path("results/final.patch").exists());

    let saved = post_to(&daemon.admin_socket(), "/admin/save_patch", "{}");
    assert!(saved.contains(r#"{"success":true}"#), "{saved}");
    let patch = fs::read_to_string(path("results/final.patch")).unwrap();
    assert!(patch.contains("+int fixed;"), "{patch}");
    assert_eq!(
        fs::read_to_string(path("repo/main.c")).unwrap(),
        "int buggy;\n"
    );
}

/// Git waits for a writer when it opens a FIFO, so this live capture hangs.
#[test]
fn a_hung_live_capture_holds_up_nothing_else() {
    let task = TempDir::new().unwrap();
    let path = |name: &str| task.path().join(name);
    let daemon = start_task(task.path());
    fs::write(path("src/main.c"), "int fixed;\n").unwrap();
    let fifo = path("src/.gitattributes");
    assert!(
        Command::new("mkfifo")
            .arg(&fifo)
            .status()
            .unwrap()
            .success()
    );

    // More than the daemon has threads for blocking work.
    let waiting: Vec<_> = (0..600)
        .map(|_| {
            let mut conn = UnixStream::connect(daemon.agent_socket()).unwrap();
            conn.write_all(b"GET /diff HTTP/1.1\r\nHost: daemon\r\n\r\n")
                .unwrap();
            conn
        })
        .collect();
    let opened = fs::File::options().write(true).open(&fifo).unwrap();

    let tool = post_to(
        &daemon.agent_socket(),
        "/tool/bash?action=execute",
        r#"{"command": "echo still here"}"#,
    );
    assert!(tool.contains("still here"), "{tool}");
    fs::remove_file(&fifo).unwrap();
    let graded = post_to(&daemon.admin_socket(), "/prepare_grading", "{}");
    assert!(graded.contains(r#"{"success":true}"#), "{graded}");
    assert_eq!(git_children(&daemon), 1, "captures ran side by side");

    // The requests share what the one after the hung capture finds.
    drop(opened);
    for mut conn in waiting {
        conn.set_read_timeout(Some(Duration::from_secs(60)))
            .unwrap();
        let mut answer = [0u8; 4096];
        let n = conn.read(&mut answer).unwrap();
        let answer = String::from_utf8_lossy(&answer[..n]);
        assert!(answer.starts_with("HTTP/1.1 200"), "{answer}");
    }
}
