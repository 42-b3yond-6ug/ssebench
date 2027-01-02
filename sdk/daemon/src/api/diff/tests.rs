use std::fs;
use std::io::Read;
use std::os::unix::fs::{MetadataExt, PermissionsExt, symlink};
use std::os::unix::net::UnixListener;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::OnceLock;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use tempfile::TempDir;

use super::{Baseline, ChangedFile, MAX_OUTPUT, Ungradable, changed_since, run_until};

const LIMIT: Duration = Duration::from_secs(60);

/// Run git in `dir` as a user would, with a throwaway identity.
fn git(dir: &Path, args: &[&str]) -> String {
    let out = Command::new("git")
        .args([
            "-c",
            "user.name=agent",
            "-c",
            "user.email=agent@example.org",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "init.defaultBranch=main",
        ])
        .args(args)
        .current_dir(dir)
        .env("GIT_CONFIG_GLOBAL", "/dev/null")
        .env("GIT_CONFIG_NOSYSTEM", "1")
        .output()
        .expect("git runs");
    assert!(
        out.status.success(),
        "git {args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    String::from_utf8_lossy(&out.stdout).into_owned()
}

fn write(dir: &Path, path: &str, content: impl AsRef<[u8]>) {
    let path = dir.join(path);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(path, content).unwrap();
}

fn mkfifo(path: &Path) {
    let path = std::ffi::CString::new(path.as_os_str().as_encoded_bytes()).unwrap();
    // SAFETY: a valid C path; mkfifo has no other preconditions.
    assert_eq!(unsafe { libc::mkfifo(path.as_ptr(), 0o644) }, 0);
}

/// A source tree committed once, as the tool image leaves it, and its baseline.
fn task() -> (TempDir, Baseline) {
    let dir = TempDir::new().unwrap();
    let (_, baseline) = task_in(dir.path());
    (dir, baseline)
}

/// [`task`] in the directory `src`.
fn task_in(src: &Path) -> (PathBuf, Baseline) {
    write(src, "lib.c", "int a;\nint b;\n");
    write(src, "sub/util.c", "void f(void) {}\n");
    write(src, "data.bin", [0u8, 1, 2, 3, 255]);
    write(src, ".gitignore", "/vendor/\n*.o\n");
    write(src, "vendor/dep.c", "vendored\n");
    git(src, &["init", "-q"]);
    git(src, &["add", "-A"]);
    git(src, &["commit", "-qm", "buggy commit"]);
    (src.to_path_buf(), Baseline::record(src).unwrap())
}

/// The grading diff, which the live diff and file list must equal.
fn diff(baseline: &Baseline) -> String {
    let graded = String::from_utf8(baseline.diff(LIMIT).unwrap().patch).unwrap();
    assert_eq!(live_diff(baseline), graded);
    let mut files = files_in(&graded);
    // A file that became a link is a deletion and an addition in the patch.
    files.dedup();
    let listed = baseline.changed_files().unwrap();
    assert_eq!(
        listed.iter().map(|f| &f.path).collect::<Vec<_>>(),
        files.iter().collect::<Vec<_>>()
    );
    graded
}

fn live_diff(baseline: &Baseline) -> String {
    String::from_utf8(baseline.live_diff().unwrap()).unwrap()
}

fn files_in(patch: &str) -> Vec<String> {
    patch
        .lines()
        .filter_map(|l| l.strip_prefix("diff --git a/"))
        .map(|l| l.split(" b/").next().unwrap().to_string())
        .collect()
}

/// Apply `patch` to a fresh export of the base commit and return that tree.
fn apply_to_base(baseline: &Baseline, patch: &[u8]) -> TempDir {
    let out = TempDir::new().unwrap();
    let archive = Command::new("git")
        .args(["--git-dir"])
        .arg(baseline.repo())
        .args(["archive", "--format=tar", baseline.base()])
        .output()
        .unwrap();
    assert!(archive.status.success());
    let mut tar = Command::new("tar")
        .args(["-x", "-C"])
        .arg(out.path())
        .stdin(std::process::Stdio::piped())
        .spawn()
        .unwrap();
    use std::io::Write;
    tar.stdin
        .take()
        .unwrap()
        .write_all(&archive.stdout)
        .unwrap();
    assert!(tar.wait().unwrap().success());
    fs::write(out.path().join("agent.patch"), patch).unwrap();
    git(out.path(), &["init", "-q"]);
    git(out.path(), &["apply", "--binary", "agent.patch"]);
    fs::remove_file(out.path().join("agent.patch")).unwrap();
    out
}

#[test]
fn takes_unstaged_staged_deleted_and_new_files() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int a;\nint c;\n");
    write(src, "sub/util.c", "void f(void) { return; }\n");
    git(src, &["add", "sub/util.c"]);
    fs::remove_file(src.join("data.bin")).unwrap();
    write(src, "new/fix.h", "#define SAFE 1\n");

    let patch = diff(&baseline);
    assert_eq!(
        files_in(&patch),
        ["data.bin", "lib.c", "new/fix.h", "sub/util.c"]
    );
    assert!(patch.contains("+#define SAFE 1"));
}

#[test]
fn leaves_out_ignored_files_and_nested_repositories() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "vendor/extra.c", "ignored\n");
    write(src, "sub/util.o", "object\n");
    write(src, "nested/n.c", "n\n");
    git(&src.join("nested"), &["init", "-q"]);
    git(&src.join("nested"), &["add", "-A"]);
    git(&src.join("nested"), &["commit", "-qm", "n"]);

    assert_eq!(diff(&baseline), "");
    assert_eq!(baseline.changed_files().unwrap(), vec![]);
    assert_eq!(baseline.commit_messages(LIMIT), "");
}

#[test]
fn takes_changes_before_and_after_the_agents_commits() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int a;\nint committed;\n");
    write(src, "added.c", "committed file\n");
    git(src, &["add", "-A"]);
    git(src, &["commit", "-qm", "fix the bug", "-m", "in detail"]);
    write(src, "later.c", "never added\n");
    write(src, "sub/util.c", "changed after the commit\n");

    let patch = diff(&baseline);
    assert_eq!(
        files_in(&patch),
        ["added.c", "later.c", "lib.c", "sub/util.c"]
    );
    let messages = baseline.commit_messages(LIMIT);
    assert!(
        messages.contains("\nfix the bug\nin detail\n\n---"),
        "{messages}"
    );
}

#[test]
fn ignores_the_agents_history_and_repository() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int fixed;\n");
    let expected = diff(&baseline);

    // Rewrite the only commit, then make the working tree its own history.
    git(src, &["commit", "-qa", "--amend", "-m", "rewritten"]);
    assert_eq!(diff(&baseline), expected);
    git(src, &["checkout", "-q", "--orphan", "other"]);
    git(src, &["commit", "-qm", "orphan"]);
    assert_eq!(diff(&baseline), expected);
    fs::remove_dir_all(src.join(".git")).unwrap();
    assert_eq!(diff(&baseline), expected);
    assert_eq!(baseline.commit_messages(LIMIT), "");
}

#[test]
fn ignores_the_agents_git_configuration() {
    let (dir, baseline) = task();
    let src = dir.path();
    let marker = dir.path().join("hook-ran");
    let hook = dir.path().join("hook.sh");
    fs::write(&hook, format!("#!/bin/sh\ntouch {}\n", marker.display())).unwrap();
    fs::set_permissions(&hook, fs::Permissions::from_mode(0o755)).unwrap();
    let hook = hook.display().to_string();
    git(src, &["config", "core.fsmonitor", &hook]);
    git(src, &["config", "diff.external", &hook]);
    git(src, &["config", "diff.noprefix", "true"]);
    git(src, &["config", "diff.evil.textconv", &hook]);
    git(src, &["config", "filter.evil.clean", &hook]);
    write(src, ".gitattributes", "*.c diff=evil filter=evil\n");
    write(src, "lib.c", "int fixed;\n");
    write(src, "new.c", "int new;\n");

    // A commit that claims a signature, and the settings that would verify it
    // with the agent's program when its messages are read.
    git(src, &["config", "log.showSignature", "true"]);
    git(src, &["config", "gpg.program", &hook]);
    git(src, &["add", "lib.c"]);
    git(src, &["commit", "-qm", "fix"]);
    let commit = git(src, &["cat-file", "commit", "HEAD"]).replacen(
        "\n\nfix",
        "\ngpgsig -----BEGIN PGP SIGNATURE-----\n x\n -----END PGP SIGNATURE-----\n\nfix",
        1,
    );
    let signed = Command::new("git")
        .args(["hash-object", "-t", "commit", "-w", "--stdin"])
        .current_dir(src)
        .stdin(std::process::Stdio::piped())
        .stdout(std::process::Stdio::piped())
        .spawn()
        .and_then(|mut child| {
            use std::io::Write;
            child.stdin.take().unwrap().write_all(commit.as_bytes())?;
            child.wait_with_output()
        })
        .unwrap();
    let signed = String::from_utf8(signed.stdout).unwrap();
    git(src, &["update-ref", "HEAD", signed.trim()]);
    // Setting it up ran the agent's hooks; the captures must not.
    let _ = fs::remove_file(&marker);

    let patch = diff(&baseline);
    baseline.changed_files().unwrap();
    let messages = baseline.commit_messages(LIMIT);
    assert!(
        !marker.exists(),
        "a command from the agent's repository ran"
    );
    assert!(patch.contains("--- a/lib.c\n+++ b/lib.c\n"), "{patch}");
    assert!(patch.contains("+int fixed;"));
    assert!(messages.starts_with(signed.trim()), "{messages}");
}

#[test]
fn reads_the_commits_on_any_branch_detached_or_packed() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int first;\n");
    git(src, &["checkout", "-qb", "work"]);
    git(src, &["commit", "-qam", "first try"]);
    write(src, "lib.c", "int second;\n");
    git(src, &["commit", "-qa", "--amend", "-m", "amended"]);
    let expected = diff(&baseline);
    let subjects = |b: &Baseline| -> Vec<String> {
        b.commit_messages(LIMIT)
            .split("---\n")
            .filter_map(|c| c.lines().nth(1).map(str::to_string))
            .collect()
    };
    assert_eq!(subjects(&baseline), ["amended"]);

    git(src, &["pack-refs", "--all"]);
    assert_eq!(subjects(&baseline), ["amended"]);
    git(src, &["checkout", "-q", "--detach"]);
    git(src, &["commit", "-q", "--allow-empty", "-m", "detached"]);
    assert_eq!(subjects(&baseline), ["detached", "amended"]);
    git(src, &["reset", "-q", "--soft", "work"]);
    assert_eq!(subjects(&baseline), ["amended"]);
    // The capture is the working tree, wherever HEAD points.
    assert_eq!(diff(&baseline), expected);
}

#[test]
fn a_head_that_never_ends_gives_no_commit_messages() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int fixed;\n");
    git(src, &["commit", "-qam", "fix"]);
    let expected = diff(&baseline);

    let head = src.join(".git/HEAD");
    fs::remove_file(&head).unwrap();
    symlink("/dev/zero", &head).unwrap();
    assert_eq!(baseline.commit_messages(LIMIT), "");
    assert_eq!(diff(&baseline), expected);

    fs::remove_file(&head).unwrap();
    fs::write(&head, "ref: refs/heads/main\n").unwrap();
    let branch = src.join(".git/refs/heads/main");
    fs::remove_file(&branch).unwrap();
    mkfifo(&branch);
    assert_eq!(baseline.commit_messages(LIMIT), "");
}

#[test]
fn captures_share_nothing_and_leave_the_repository_as_recorded() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int fixed;\n");
    write(src, "new.c", "int new;\n");
    git(src, &["add", "-A"]);
    git(src, &["commit", "-qm", "fix"]);
    write(src, "later.c", "int later;\n");

    let expected = diff(&baseline);
    let patches: Vec<Vec<u8>> = std::thread::scope(|s| {
        let workers: Vec<_> = (0..8)
            .map(|_| {
                s.spawn(|| {
                    baseline.changed_files().unwrap();
                    baseline.commit_messages(LIMIT);
                    baseline.live_diff().unwrap()
                })
            })
            .collect();
        workers.into_iter().map(|w| w.join().unwrap()).collect()
    });
    for patch in patches {
        assert_eq!(String::from_utf8(patch).unwrap(), expected);
    }

    let mut left: Vec<_> = fs::read_dir(baseline.dir.path())
        .unwrap()
        .map(|e| e.unwrap().file_name())
        .collect();
    left.sort();
    assert_eq!(
        left,
        ["index", "repo.git"],
        "a capture left its scratch directory"
    );
    let index = fs::metadata(baseline.dir.path().join("index")).unwrap();
    assert_eq!(index.permissions().mode() & 0o777, 0o600);
    let mut stack = vec![baseline.repo()];
    while let Some(path) = stack.pop() {
        let meta = fs::symlink_metadata(&path).unwrap();
        assert_eq!(meta.permissions().mode() & 0o222 & !0o200, 0, "{path:?}");
        if meta.is_dir() {
            assert_eq!(meta.permissions().mode() & 0o777, 0o755, "{path:?}");
            stack.extend(fs::read_dir(&path).unwrap().map(|e| e.unwrap().path()));
        } else {
            assert_eq!(meta.permissions().mode() & 0o777, 0o444, "{path:?}");
        }
    }
}

#[test]
fn keeps_binary_files_and_symlinks() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "data.bin", [9u8, 0, 8, 0, 7]);
    write(src, "new.bin", [0u8, 159, 146, 150]);
    symlink("/etc/hostname", src.join("link")).unwrap();

    let patch = diff(&baseline);
    assert!(patch.contains("GIT binary patch"));
    assert!(patch.contains("new file mode 120000"));
    assert!(patch.contains("\n+/etc/hostname\n"));

    let applied = apply_to_base(&baseline, patch.as_bytes());
    assert_eq!(
        fs::read(applied.path().join("new.bin")).unwrap(),
        [0u8, 159, 146, 150]
    );
    assert_eq!(
        fs::read(applied.path().join("data.bin")).unwrap(),
        [9u8, 0, 8, 0, 7]
    );
    assert_eq!(
        fs::read_link(applied.path().join("link")).unwrap(),
        Path::new("/etc/hostname")
    );
}

#[test]
fn the_patch_rebuilds_the_working_tree_from_the_base() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int a;\nint b;\nint c;\n");
    write(src, "odd name [x]*.c", "literal pathspec\n");
    write(src, "sub/new dir/é.c", "unicode\n");
    fs::set_permissions(src.join("sub/util.c"), fs::Permissions::from_mode(0o755)).unwrap();
    git(src, &["add", "-A"]);
    git(src, &["commit", "-qm", "partial"]);
    fs::remove_file(src.join("lib.c")).unwrap();

    let applied = apply_to_base(&baseline, &baseline.diff(LIMIT).unwrap().patch);
    for path in [
        "odd name [x]*.c",
        "sub/new dir/é.c",
        "sub/util.c",
        "data.bin",
    ] {
        assert_eq!(
            fs::read(applied.path().join(path)).unwrap(),
            fs::read(src.join(path)).unwrap(),
            "{path}"
        );
    }
    assert!(!applied.path().join("lib.c").exists());
    let mode = fs::metadata(applied.path().join("sub/util.c"))
        .unwrap()
        .permissions()
        .mode();
    assert_eq!(mode & 0o111, 0o111);
}

#[test]
fn repeated_captures_agree_and_store_no_content() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int fixed;\n");
    write(src, "big.bin", vec![7u8; 1 << 20]);
    let stored = || {
        let out = Command::new("du")
            .args(["-sk"])
            .arg(baseline.repo().join("objects"))
            .output()
            .unwrap();
        let kib = String::from_utf8_lossy(&out.stdout);
        kib.split_whitespace()
            .next()
            .unwrap()
            .parse::<u64>()
            .unwrap()
    };
    let before = stored();

    let first = baseline.diff(LIMIT).unwrap().patch;
    assert_eq!(baseline.diff(LIMIT).unwrap().patch, first);
    // New files are listed without their content; at most git's empty blob is added.
    assert!(stored() <= before + 8, "{} KiB -> {} KiB", before, stored());

    fs::remove_file(src.join("big.bin")).unwrap();
    assert_eq!(files_in(&diff(&baseline)), ["lib.c"]);
}

#[test]
fn lists_the_changed_files_with_line_counts() {
    let (dir, baseline) = task();
    let src = dir.path();
    write(src, "lib.c", "int a;\nint c;\nint d;\n");
    fs::remove_file(src.join("sub/util.c")).unwrap();
    write(src, "new.c", "one\ntwo\n");
    write(src, "data.bin", [5u8, 0, 5]);

    let file = |path: &str, status: &str, additions, deletions| ChangedFile {
        path: path.into(),
        status: status.into(),
        additions,
        deletions,
    };
    assert_eq!(
        baseline.changed_files().unwrap(),
        vec![
            file("data.bin", "modified", 0, 0),
            file("lib.c", "modified", 2, 1),
            file("new.c", "added", 2, 0),
            file("sub/util.c", "deleted", 0, 1),
        ]
    );
}

/// Set the modification time of `path`, not following a link.
fn set_mtime(path: &Path, from: &str) {
    let out = Command::new("touch")
        .args(["-h", "-d", from])
        .arg(path)
        .status()
        .unwrap();
    assert!(out.success());
}

/// A tree whose files are older than its index, as a task's are, so that git
/// trusts the stat data rather than reading them as "racy".
fn old_task(before_record: impl FnOnce(&Path)) -> (TempDir, Baseline) {
    let dir = TempDir::new().unwrap();
    let src = dir.path();
    for name in [
        "same.c",
        "swapped.c",
        "mode.c",
        "gone.c",
        "typed.c",
        "early.c",
    ] {
        write(src, name, "int a;\n");
        set_mtime(&src.join(name), OLD);
    }
    symlink("same.c", src.join("link")).unwrap();
    git(src, &["init", "-q"]);
    git(src, &["add", "-A"]);
    git(src, &["commit", "-qm", "buggy commit"]);
    before_record(src);
    let baseline = Baseline::record(src).unwrap();
    // The index has no stat data of files that changed in its own second.
    wait_for_the_next_second();
    baseline.kept_index().unwrap();
    (dir, baseline)
}

fn wait_for_the_next_second() {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
    thread::sleep(Duration::from_millis(1020 - u64::from(now.subsec_millis())));
}

const OLD: &str = "2020-01-01T00:00:00Z";

#[test]
fn the_live_diff_sees_edits_that_keep_size_and_mtime() {
    let (dir, baseline) = old_task(|_| {});
    let src = dir.path();
    assert_eq!(diff(&baseline), "");

    // In place: only the ctime tells.
    write(src, "same.c", "int b;\n");
    set_mtime(&src.join("same.c"), OLD);
    // Another inode.
    write(src, "new", "int c;\n");
    set_mtime(&src.join("new"), OLD);
    fs::rename(src.join("new"), src.join("swapped.c")).unwrap();
    fs::set_permissions(src.join("mode.c"), fs::Permissions::from_mode(0o755)).unwrap();
    fs::remove_file(src.join("gone.c")).unwrap();
    fs::remove_file(src.join("typed.c")).unwrap();
    symlink("same.c", src.join("typed.c")).unwrap();
    fs::remove_file(src.join("link")).unwrap();
    symlink("mode.c", src.join("link")).unwrap();

    assert_eq!(
        files_in(&diff(&baseline)),
        // A file that became a link is a deletion and an addition.
        [
            "gone.c",
            "link",
            "mode.c",
            "same.c",
            "swapped.c",
            "typed.c",
            "typed.c"
        ]
    );
}

#[test]
fn the_live_diff_sees_files_changed_before_the_baseline() {
    let (_dir, baseline) = old_task(|src| {
        write(src, "early.c", "int z;\n");
        set_mtime(&src.join("early.c"), OLD);
        fs::remove_file(src.join("gone.c")).unwrap();
    });
    assert_eq!(files_in(&diff(&baseline)), ["early.c", "gone.c"]);
}

#[test]
fn the_live_diff_sees_a_replaced_tree() {
    let (dir, baseline) = old_task(|_| {});
    let src = dir.path();
    let copy = TempDir::new().unwrap();
    let cp = |from: &Path, to: &Path| {
        let status = Command::new("cp")
            .arg("-a")
            .arg(from.join("."))
            .arg(to)
            .status()
            .unwrap();
        assert!(status.success());
    };
    cp(src, copy.path());
    write(copy.path(), "same.c", "int b;\n");
    set_mtime(&copy.path().join("same.c"), OLD);
    for entry in fs::read_dir(src).unwrap() {
        let path = entry.unwrap().path();
        if path.is_dir() && !path.is_symlink() {
            fs::remove_dir_all(path).unwrap();
        } else {
            fs::remove_file(path).unwrap();
        }
    }
    cp(copy.path(), src);

    assert_eq!(files_in(&diff(&baseline)), ["same.c"]);
}

#[test]
fn a_copy_of_the_index_keeps_its_mtime() {
    let (_dir, baseline) = task();
    let mtime = |path: &Path| fs::metadata(path).unwrap().modified().unwrap();
    let capture = baseline.capture(baseline.kept_index()).unwrap();
    assert_eq!(
        mtime(&capture.scratch.path().join("index")),
        mtime(baseline.kept_index().unwrap())
    );
}

#[test]
fn without_the_index_the_live_diff_reads_every_file() {
    let (dir, mut baseline) = task();
    baseline.index = OnceLock::from(None);
    write(dir.path(), "lib.c", "int fixed;\n");
    assert_eq!(files_in(&diff(&baseline)), ["lib.c"]);
}

/// Only what is displayed may depend on the kept index.
#[test]
fn a_wrong_index_hides_nothing_from_grading() {
    let (dir, baseline) = task();
    let index = baseline.kept_index().unwrap();
    let out = Command::new("git")
        .args(["update-index", "--assume-unchanged", "lib.c"])
        .current_dir(dir.path())
        .env("GIT_INDEX_FILE", index)
        .status()
        .unwrap();
    assert!(out.success());
    write(dir.path(), "lib.c", "int fixed;\n");

    assert_eq!(live_diff(&baseline), "");
    assert_eq!(
        files_in(&String::from_utf8(baseline.diff(LIMIT).unwrap().patch).unwrap()),
        ["lib.c"]
    );
}

/// The files of the kept index that have stat data.
fn files_with_stat_data(baseline: &Baseline) -> Vec<String> {
    let index = baseline.kept_index().unwrap();
    let capture = baseline.capture(Some(index)).unwrap();
    let entries = capture.git(&["ls-files", "-s", "-z", "--debug"]).unwrap();
    let recent = changed_since(&entries, 1).unwrap();
    super::split_nul(&recent)
        .map(|e| {
            String::from_utf8_lossy(e)
                .split_once('\t')
                .unwrap()
                .1
                .into()
        })
        .collect()
}

#[test]
fn a_file_changed_in_the_second_of_the_index_is_read_again() {
    let (dir, baseline) = task();
    let src = dir.path();
    wait_for_the_next_second();
    set_mtime(&src.join("lib.c"), OLD);
    assert_eq!(live_diff(&baseline), "");
    write(src, "lib.c", "int v;\nint w;\n");
    set_mtime(&src.join("lib.c"), OLD);

    assert_eq!(files_in(&live_diff(&baseline)), ["lib.c"]);
    // The others changed earlier, so the live view need not read them.
    assert_eq!(
        files_with_stat_data(&baseline),
        [".gitignore", "data.bin", "sub/util.c"]
    );
}

/// The agent's user could put another index in the place of one that git makes
/// as that user.
#[test]
fn the_index_is_made_as_another_user_than_the_agents() {
    let (dir, mut baseline) = task();
    let private = dir.path().join("lib.c");
    fs::set_permissions(&private, fs::Permissions::from_mode(0o600)).unwrap();
    let owner = fs::metadata(&private).unwrap();
    baseline.user = Some((owner.uid(), owner.gid()));
    wait_for_the_next_second();

    // Only root may hand the index to another user; there, the other user
    // cannot read the file.
    if baseline.kept_index().is_some() {
        assert!(!files_with_stat_data(&baseline).contains(&"lib.c".to_string()));
    }
}

#[test]
fn a_live_capture_that_hangs_is_killed() {
    let (dir, mut baseline) = task();
    baseline.live_limit = Duration::from_millis(300);
    // Git waits for a writer when it opens this.
    let fifo = dir.path().join(".gitattributes");
    mkfifo(&fifo);

    let start = Instant::now();
    let error = baseline.live_diff().unwrap_err().to_string();
    assert!(error.contains("took too long"), "{error}");
    assert!(start.elapsed() < Duration::from_secs(20));

    fs::remove_file(&fifo).unwrap();
    baseline.live_limit = Duration::from_secs(60);
    write(dir.path(), "lib.c", "int fixed;\n");
    assert_eq!(files_in(&diff(&baseline)), ["lib.c"]);
}

#[test]
fn entries_without_stat_data_as_git_prints_it_are_an_error() {
    let entry = b"100644 78981922613b2afb6025042ff6bd878ac1994e85 0\ta b\0".to_vec();
    let stat = |second| {
        format!(
            "  ctime: {second}:5\n  mtime: 1:2\n  dev: 1\tino: 2\n  uid: 1\tgid: 1\n  size: 2\tflags: 0\n"
        )
    };
    let listing = [&entry[..], stat(7).as_bytes(), &entry, stat(8).as_bytes()].concat();
    assert_eq!(changed_since(&listing, 8).unwrap(), entry);
    assert_eq!(changed_since(&listing, 9).unwrap(), b"");
    assert!(changed_since(&entry, 9).is_err());
    assert!(changed_since(&listing[..listing.len() - 1], 9).is_err());
}

#[test]
fn grading_takes_the_tree_without_what_git_cannot_read() {
    let chmod = |path: &Path, mode| fs::set_permissions(path, PermissionsExt::from_mode(mode));
    type Plant = Box<dyn Fn(&Path)>;
    let cases: [(&str, Plant, &[&str]); 9] = [
        (
            "pipes with the names git reads",
            Box::new(|src| {
                fs::remove_file(src.join(".gitignore")).unwrap();
                mkfifo(&src.join(".gitignore"));
                mkfifo(&src.join(".gitattributes"));
                mkfifo(&src.join("sub/.gitignore"));
            }),
            // Without the ignore file, the ignored directory is new.
            &[".gitignore", "lib.c", "vendor/dep.c"],
        ),
        (
            "a tracked file that became a pipe",
            Box::new(|src| {
                fs::remove_file(src.join("sub/util.c")).unwrap();
                mkfifo(&src.join("sub/util.c"));
            }),
            &["lib.c", "sub/util.c"],
        ),
        (
            "a tracked file that became a socket",
            Box::new(|src| {
                fs::remove_file(src.join("data.bin")).unwrap();
                UnixListener::bind(src.join("data.bin")).unwrap();
            }),
            &["data.bin", "lib.c"],
        ),
        (
            "a new pipe and a new socket",
            Box::new(|src| {
                mkfifo(&src.join("pipe"));
                UnixListener::bind(src.join("socket")).unwrap();
            }),
            &["lib.c"],
        ),
        (
            "a pipe in the agent's repository",
            Box::new(|src| {
                fs::create_dir_all(src.join(".git/objects/info")).unwrap();
                mkfifo(&src.join(".git/objects/info/alternates"));
            }),
            &["lib.c"],
        ),
        (
            "files that nobody may read",
            Box::new(move |src| {
                write(src, "new.c", "new\n");
                chmod(&src.join("new.c"), 0).unwrap();
                chmod(&src.join("sub/util.c"), 0).unwrap();
            }),
            &["lib.c", "new.c"],
        ),
        (
            "a directory that nobody may enter",
            Box::new(move |src| {
                write(src, "sub/deep/new.c", "new\n");
                chmod(&src.join("sub/deep"), 0).unwrap();
                chmod(&src.join("sub"), 0).unwrap();
            }),
            &["lib.c", "sub/deep/new.c"],
        ),
        (
            "a tree that nobody may enter",
            Box::new(move |src| chmod(src, 0).unwrap()),
            &["lib.c"],
        ),
        (
            "a pipe that a link names",
            Box::new(|src| {
                mkfifo(&src.join("../pipe-outside"));
                symlink("../pipe-outside", src.join(".gitattributes")).unwrap();
            }),
            &[".gitattributes", "lib.c"],
        ),
    ];
    for (what, plant, expected) in cases {
        let outer = TempDir::new().unwrap();
        let (dir, baseline) = task_in(&outer.path().join("src"));
        write(&dir, "lib.c", "int fixed;\n");
        git(&dir, &["commit", "-qam", "fix"]);
        plant(&dir);

        let start = Instant::now();
        let patch = baseline
            .diff(LIMIT)
            .unwrap_or_else(|e| panic!("{what}: {e:#}"))
            .patch;
        assert_eq!(
            files_in(&String::from_utf8(patch).unwrap()),
            expected,
            "{what}"
        );
        assert!(baseline.commit_messages(LIMIT).contains("fix"), "{what}");
        assert!(start.elapsed() < LIMIT, "{what}");
    }
}

#[test]
fn grading_blames_the_tree_for_a_capture_that_fails() {
    let (dir, baseline) = task();
    // More than a capture may print, in a file that does not compress.
    let mut noise = vec![0u8; MAX_OUTPUT as usize];
    fs::File::open("/dev/urandom")
        .unwrap()
        .read_exact(&mut noise)
        .unwrap();
    write(dir.path(), "noise", &noise);
    let error = baseline.diff(LIMIT).err().unwrap();
    assert!(error.is::<Ungradable>(), "{error:#}");
    assert!(
        format!("{error:#}").contains("printed more than"),
        "{error:#}"
    );

    fs::remove_file(dir.path().join("noise")).unwrap();
    // No user may read a directory in the place of an ignore file.
    fs::create_dir(dir.path().join("sub/.gitignore")).unwrap();
    assert_eq!(diff(&baseline), "");

    // A baseline that is gone is the daemon's own trouble.
    fs::remove_dir_all(baseline.repo()).unwrap();
    let error = baseline.diff(LIMIT).err().unwrap();
    assert!(!error.is::<Ungradable>(), "{error:#}");
}

#[test]
fn a_command_ends_at_its_deadline() {
    let mut sleep = Command::new("sleep");
    sleep.arg("60");
    let start = Instant::now();
    let error = run_until(sleep, None, start + Duration::from_millis(200)).unwrap_err();
    assert_eq!(error.to_string(), "sleep 60 took too long");
    assert!(start.elapsed() < Duration::from_secs(20));
}
