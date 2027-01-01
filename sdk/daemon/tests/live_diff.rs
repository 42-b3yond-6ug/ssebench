//! What is graded never depends on the index that the live diff keeps.

mod common;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use common::{get, post_to, start};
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

#[test]
fn grading_sees_a_change_that_a_wrong_index_hides() {
    let task = TempDir::new().unwrap();
    let path = |name: &str| task.path().join(name);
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
    git(task.path(), &["clone", "-q", "src", "repo"], None);

    let daemon = start(
        Stdio::null(),
        &[
            ("SSE_BENCH_PATH", task.path().to_str().unwrap()),
            ("SSE_REPO_PATH", path("repo").to_str().unwrap()),
            ("SSE_RESULTS", path("results").to_str().unwrap()),
            ("TMPDIR", path("tmp").to_str().unwrap()),
        ],
        "true",
    );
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
