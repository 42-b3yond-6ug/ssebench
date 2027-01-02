use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};

use crate::util::ssebench_repo_path;

use super::diff::{Baseline, Changes, blame_the_tree, run_until};

/// How long each of the steps that read what the agent left may take, so that
/// the checks keep most of the time that grading has.
const STEP_LIMIT: Duration = Duration::from_secs(5 * 60);

/// Prepare the grading environment.
///
/// This operation:
///   1. Captures the agent's changes against the task's base commit (see
///      [`Baseline::diff`]) and the messages of its commits.
///   2. Saves them to the archive directory (`final.patch`, `commits.log`).
///   3. Applies the agent's diff to `$SSE_REPO_PATH` — a pre-populated clean
///      clone of the original repo that retains vendor code, downloaded caches,
///      and other gitignored-but-necessary files.
///
/// The live source folder is **not** modified, so no build artifacts or cached
/// dependencies are destroyed.  Tests and builds during grading must use
/// `$SSE_REPO_PATH` as their source root (see `Bencher` with `grading = true`).
///
/// An error is [`Ungradable`](super::diff::Ungradable) when what the agent left
/// is the reason.
pub fn prepare_grading(baseline: &Baseline, archive_dir: &Path) -> Result<()> {
    // 1. and 2. Capture and save the agent's diff and commit messages
    let changes = save_changes(baseline, archive_dir)?;
    std::fs::write(
        archive_dir.join("commits.log"),
        baseline.commit_messages(STEP_LIMIT),
    )
    .context("failed to write commits.log")?;

    // 3. Apply the agent's diff to $SSE_REPO_PATH (only if non-empty)
    let repo = ssebench_repo_path();
    if !changes.patch.trim_ascii().is_empty() {
        make_room(&repo, &changes.new_files).context("failed to prepare the repo")?;
        apply_patch(&repo, &changes.patch, STEP_LIMIT)
            .context("failed to apply agent patch to repo")?;
    }

    Ok(())
}

/// Capture the agent's changes and save them to `final.patch`, without
/// touching anything that grades. What reads the agent's tree runs as its
/// owner, so this is safe next to a process that the agent left.
pub fn save_changes(baseline: &Baseline, archive_dir: &Path) -> Result<Changes> {
    let changes = baseline
        .diff(STEP_LIMIT)
        .context("failed to capture agent diff")?;
    std::fs::create_dir_all(archive_dir)
        .with_context(|| format!("failed to create archive dir: {}", archive_dir.display()))?;
    write_whole(&archive_dir.join("final.patch"), &changes.patch)
        .context("failed to write final.patch")?;
    Ok(changes)
}

/// Write `path` in one step: the run may be graded again from this file, so a
/// full disk must not leave a part of it.
fn write_whole(path: &Path, content: &[u8]) -> std::io::Result<()> {
    let part = path.with_extension("part");
    std::fs::write(&part, content)
        .and_then(|()| std::fs::rename(&part, path))
        .inspect_err(|_| {
            let _ = std::fs::remove_file(&part);
        })
}

/// Remove the files of `repo` that `new_files` take the place of.
///
/// `repo` has files that git ignores, such as `vendor`. An agent that changes
/// `.gitignore` makes them new files of its patch, and git refuses to create a
/// file that is there.
fn make_room(repo: &Path, new_files: &[PathBuf]) -> Result<()> {
    for path in new_files {
        // The patch removes a link that has become a folder.
        let behind_link = (path.ancestors().skip(1)).any(|dir| repo.join(dir).is_symlink());
        let file = repo.join(path);
        if !behind_link && file.symlink_metadata().is_ok_and(|meta| !meta.is_dir()) {
            std::fs::remove_file(&file)
                .with_context(|| format!("failed to remove {}", file.display()))?;
        }
    }
    Ok(())
}

/// Pipe a patch into `git apply --binary` via stdin. The error is
/// [`Ungradable`](super::diff::Ungradable) when git refuses the patch.
fn apply_patch(cwd: &Path, patch: &[u8], limit: Duration) -> Result<()> {
    let mut apply = Command::new("git");
    apply.args(["apply", "--binary"]).current_dir(cwd);
    run_until(apply, Some(patch), Instant::now() + limit).map_err(blame_the_tree)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::diff::Ungradable;
    use super::*;

    #[test]
    fn a_patch_that_does_not_apply_is_the_agents_doing() {
        let dir = tempfile::TempDir::new().unwrap();
        let limit = STEP_LIMIT;
        let patch = b"diff --git a/f b/f\n--- a/f\n+++ b/f\n@@ -1 +1 @@\n-a\n+b\n";
        let error = apply_patch(dir.path(), patch, limit).unwrap_err();
        assert!(error.is::<Ungradable>(), "{error:#}");

        let error = apply_patch(&dir.path().join("gone"), patch, limit).unwrap_err();
        assert!(!error.is::<Ungradable>(), "{error:#}");
    }

    #[test]
    fn a_patch_that_cannot_be_written_whole_leaves_nothing() {
        let dir = tempfile::TempDir::new().unwrap();
        let patch = dir.path().join("final.patch");
        write_whole(&patch, b"all of it").unwrap();
        assert_eq!(std::fs::read(&patch).unwrap(), b"all of it");

        // Nothing can take the place of a folder that is not empty.
        let taken = dir.path().join("taken");
        std::fs::create_dir_all(taken.join("in")).unwrap();
        write_whole(&taken, b"all of it").unwrap_err();
        assert!(!dir.path().join("taken.part").exists());
    }

    /// A graded copy has the files that git ignores, and the agent can make
    /// them part of its patch.
    #[test]
    fn a_patch_replaces_files_that_git_ignored() {
        let dir = tempfile::TempDir::new().unwrap();
        let (src, repo) = (dir.path().join("src"), dir.path().join("repo"));
        let sh = |script: &str| {
            let mut sh = Command::new("sh");
            sh.args(["-ec", script]).current_dir(dir.path());
            assert!(sh.status().unwrap().success(), "{script}");
        };
        sh("mkdir -p src/vendor/lib src/docs; cd src; git init -q .
            echo vendor > .gitignore; echo old | tee vendor/lib/a vendor/lib/b docs/a > /dev/null
            ln -s docs link; git add .
            git -c user.name=t -c user.email=t@t -c commit.gpgsign=false commit -qm base; cp -a . ../repo");
        let baseline = Baseline::record(&src).unwrap();
        sh("cd src; rm .gitignore link; echo new > vendor/lib/a; mkdir link; echo new > link/a");

        let changes = baseline.diff(STEP_LIMIT).unwrap();
        make_room(&repo, &changes.new_files).unwrap();
        apply_patch(&repo, &changes.patch, STEP_LIMIT).unwrap();
        sh("diff -r --exclude=.git src repo");
    }
}
