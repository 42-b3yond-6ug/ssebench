//! Capture of the agent's changes to the source tree.
//!
//! The agent owns the source tree and its `.git`: it may commit, amend,
//! rewrite history, change the repository's configuration or delete it. The
//! capture depends on none of that. At startup, before the agent runs,
//! [`record_baseline`] copies the tree's single commit into a private
//! repository. A capture then diffs the working tree against that commit with
//! its own index and an empty configuration, so it takes every change: staged
//! or not, committed or not, and new files that are not ignored.
//!
//! Grading starts from an empty index, so git reads every file. The live view,
//! which a viewer polls, starts from a copy of one kept index, whose stat data
//! lets git skip the files that did not change. It can therefore differ from
//! the graded patch in one way: a `.gitattributes` the agent edits applies only
//! to the files it also changed.
//!
//! When the daemon runs as root, git runs as the owner of the source tree, the
//! agent's user: whatever the agent put in the tree is read with the agent's
//! own permissions, never with the daemon's. The private repository belongs
//! to the daemon and is read-only to the agent's user, so the agent can
//! neither remove it nor change its configuration or the base commit; what
//! git writes during a capture (its index, the empty blob of new files) goes
//! to a scratch directory made for that capture alone.

use std::ffi::OsStr;
use std::fs::File;
use std::io::Write;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::OnceLock;

use anyhow::{Context, Result, anyhow, bail};
use serde::Serialize;
use tempfile::TempDir;

/// `nobody`, which runs nothing else in the container.
const INDEX_USER: (u32, u32) = (65534, 65534);

static BASELINE: OnceLock<std::result::Result<Baseline, String>> = OnceLock::new();

/// Record the baseline of the source tree. Call it once, at startup, before
/// the agent can change the tree.
pub fn record_baseline(source_folder: &Path) {
    let baseline = Baseline::record(source_folder).map_err(|e| format!("{e:#}"));
    match &baseline {
        Ok(b) => log::info!(
            "Recorded the baseline of {}: {}",
            source_folder.display(),
            b.base()
        ),
        Err(e) => log::error!("No baseline of {}: {}", source_folder.display(), e),
    }
    if BASELINE.set(baseline).is_err() {
        log::warn!("The baseline was already recorded");
    }
}

/// The baseline recorded at startup.
pub fn baseline() -> Result<&'static Baseline> {
    match BASELINE.get() {
        Some(Ok(baseline)) => Ok(baseline),
        Some(Err(e)) => Err(anyhow!("no baseline of the source tree: {e}")),
        None => Err(anyhow!("the baseline of the source tree was not recorded")),
    }
}

/// One file the agent changed, for `GET /files`.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ChangedFile {
    pub path: String,
    /// `added`, `deleted` or `modified`.
    pub status: String,
    /// Lines added; 0 for a binary file.
    pub additions: u32,
    /// Lines deleted; 0 for a binary file.
    pub deletions: u32,
}

/// The source tree's initial commit, kept in a private repository.
pub struct Baseline {
    /// Holds `repo.git` and the scratch directory of each capture; it and
    /// the repository belong to the daemon's user and only it can write them.
    dir: TempDir,
    worktree: PathBuf,
    base: String,
    /// See [`Baseline::kept_index`].
    index: OnceLock<Option<PathBuf>>,
    /// User and group to run git as, when the daemon runs as root and the
    /// tree belongs to another user.
    user: Option<(u32, u32)>,
}

impl Baseline {
    /// Copy the commit at `HEAD` of the repository in `worktree`, with its
    /// objects, into a new private repository.
    pub fn record(worktree: &Path) -> Result<Self> {
        let dir = tempfile::Builder::new()
            .prefix("ssebench-baseline-")
            .tempdir()
            .context("failed to create the baseline directory")?;
        let tree = std::fs::metadata(worktree)
            .with_context(|| format!("source tree {}", worktree.display()))?;
        // The directory was just created, so it belongs to the daemon's user.
        let daemon_uid = std::fs::metadata(dir.path())?.uid();
        let user = (daemon_uid == 0 && tree.uid() != 0).then(|| (tree.uid(), tree.gid()));
        std::fs::set_permissions(dir.path(), std::fs::Permissions::from_mode(0o755))?;

        let baseline = Baseline {
            dir,
            worktree: worktree.to_path_buf(),
            base: String::new(),
            index: OnceLock::new(),
            user,
        };
        let repo = baseline.repo();
        std::fs::create_dir(&repo)?;
        // git clones as the tree's owner, which reads the tree; the agent has
        // not started yet, so the copy is the daemon's again before it can.
        give_to(user, &repo)?;
        let scratch = baseline.scratch(user, None)?;
        let mut clone = baseline.bare_command(user, scratch.path());
        clone
            .args([
                "clone",
                "--quiet",
                "--bare",
                "--local",
                "--no-hardlinks",
                "--",
            ])
            .arg(worktree)
            .arg(&repo);
        run(clone, None).context("failed to copy the source tree's repository")?;
        drop(scratch);
        make_read_only(
            &repo,
            daemon_uid,
            std::fs::metadata(baseline.dir.path())?.gid(),
        )
        .context("failed to take the baseline repository back from the tree's owner")?;

        let head = baseline
            .capture(None)?
            .git(&["rev-parse", "--verify", "HEAD^{commit}"])?;
        Ok(Baseline {
            base: String::from_utf8_lossy(&head).trim().to_string(),
            ..baseline
        })
    }

    /// The index of the base commit with the stat data of the working tree,
    /// for the live view only, in a file that only the daemon can read or
    /// write. The first caller makes it, so that a run nobody watches does not
    /// pay for it, and the others wait. Without one, the live view reads every
    /// file.
    fn kept_index(&self) -> Option<&Path> {
        self.index
            .get_or_init(|| {
                self.make_index()
                    .inspect_err(|e| log::warn!("The live diff reads every file: {e:#}"))
                    .ok()
            })
            .as_deref()
    }

    /// Git makes the index as a user of its own: as the agent's user, the
    /// running agent could put another index in its place. A file that user
    /// cannot read gets no stat data, so every capture reads it.
    fn make_index(&self) -> Result<PathBuf> {
        let capture = self.capture_as(self.user.map(|_| INDEX_USER), None)?;
        capture.git(&["read-tree", &self.base])?;
        // With -q, a file that differs from the commit is not an error.
        capture.git(&["update-index", "-q", "--refresh"])?;
        let index = self.dir.path().join("index");
        copy_with_mtime(&capture.scratch.path().join("index"), &index)
            .context("failed to keep the index")?;
        Ok(index)
    }

    /// The commit the capture diffs against.
    pub fn base(&self) -> &str {
        &self.base
    }

    /// The agent's changes: a patch from the base commit to the working tree,
    /// with binary changes and new files that are not ignored.
    ///
    /// This is what is graded, so git reads every file again, whatever its
    /// stat data says.
    pub fn diff(&self) -> Result<Vec<u8>> {
        self.diff_from(None)
    }

    /// [`Baseline::diff`] for display: git reads only the files whose stat
    /// data differs from the kept index.
    pub fn live_diff(&self) -> Result<Vec<u8>> {
        self.diff_from(self.kept_index())
    }

    fn diff_from(&self, index: Option<&Path>) -> Result<Vec<u8>> {
        let capture = self.capture(index)?;
        capture.stage_working_tree()?;
        capture.git(&[
            "diff",
            "--binary",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            &self.base,
        ])
    }

    /// The files [`Baseline::live_diff`] changes, with their line counts, for
    /// display.
    pub fn changed_files(&self) -> Result<Vec<ChangedFile>> {
        let capture = self.capture(self.kept_index())?;
        capture.stage_working_tree()?;
        let status = capture.git(&["diff", "--name-status", "-z", "--no-renames", &self.base])?;
        let numstat = capture.git(&["diff", "--numstat", "-z", "--no-renames", &self.base])?;

        let counts: std::collections::HashMap<String, (u32, u32)> = split_nul(&numstat)
            .filter_map(|record| {
                let mut fields = record.splitn(3, |&b| b == b'\t');
                let additions = parse_count(fields.next()?);
                let deletions = parse_count(fields.next()?);
                Some((lossy(fields.next()?), (additions, deletions)))
            })
            .collect();

        let fields: Vec<&[u8]> = split_nul(&status).collect();
        Ok(fields
            .as_chunks::<2>()
            .0
            .iter()
            .map(|[status, path]| {
                let path = lossy(path);
                let status = match status.first() {
                    Some(b'A') => "added",
                    Some(b'D') => "deleted",
                    _ => "modified",
                };
                let (additions, deletions) = counts.get(&path).copied().unwrap_or((0, 0));
                ChangedFile {
                    path,
                    status: status.to_string(),
                    additions,
                    deletions,
                }
            })
            .collect())
    }

    /// Hash, subject and body of each commit the agent made on top of the
    /// base, from the agent's own repository; empty when it made none or its
    /// repository no longer has them.
    pub fn commit_messages(&self) -> String {
        match self.agent_commits() {
            Ok(messages) => messages,
            Err(e) => {
                log::warn!("No commit messages: {e:#}");
                String::new()
            }
        }
    }

    /// The agent's repository is read for its `HEAD` and its objects only:
    /// git runs on the private repository, so no setting of the agent's (a
    /// signature program, a fetch of missing objects) applies.
    fn agent_commits(&self) -> Result<String> {
        let Some(head) = self.agent_head() else {
            return Ok(String::new());
        };
        let capture = self.capture(None)?;
        let objects = self.worktree.join(".git").join("objects");
        let mut log = capture.command(&[&objects]);
        log.args(["log", "--no-show-signature", "--format=%H%n%s%n%b%n---"])
            .arg(format!("{}..{head}", self.base));
        run(log, None).map(|out| String::from_utf8_lossy(&out).into_owned())
    }

    /// The commit at `HEAD` of the agent's repository, read from its files as
    /// the tree's owner: a symbolic ref is followed to a loose or packed ref.
    fn agent_head(&self) -> Option<String> {
        let git = self.worktree.join(".git");
        let mut content = self.read_as_user(&git.join("HEAD"))?;
        // A ref may name another; git stops at five levels.
        for _ in 0..5 {
            let text = String::from_utf8_lossy(&content).trim().to_string();
            let Some(name) = text.strip_prefix("ref: ") else {
                return is_object_id(&text).then_some(text);
            };
            if !is_branch_like_ref(name) {
                return None;
            }
            content = match self.read_as_user(&git.join(name)) {
                Some(content) => content,
                None => return packed_ref(&self.read_as_user(&git.join("packed-refs"))?, name),
            };
        }
        None
    }

    /// The first 16 MiB of `path`, read as the tree's owner; none when it is
    /// not a regular file or cannot be read. A device or a FIFO the agent puts
    /// there would never end. The check and the read cannot be raced: this
    /// runs once grading starts, when no process of the agent's is left.
    fn read_as_user(&self, path: &Path) -> Option<Vec<u8>> {
        let mut read = Command::new("sh");
        read.env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .args([
                "-c",
                r#"test -f "$1" && exec head -c 16777216 -- "$1""#,
                "sh",
            ])
            .arg(path);
        if let Some((uid, gid)) = self.user {
            use std::os::unix::process::CommandExt;
            read.uid(uid).gid(gid);
        }
        run(read, None).ok()
    }

    fn repo(&self) -> PathBuf {
        self.dir.path().join("repo.git")
    }

    /// A new scratch directory for one git command or capture, which only
    /// `user`, as whom git runs, can use; removed when dropped. It starts with
    /// a copy of `index`, if given.
    fn scratch(&self, user: Option<(u32, u32)>, index: Option<&Path>) -> Result<TempDir> {
        let scratch = tempfile::Builder::new()
            .prefix("capture-")
            .tempdir_in(self.dir.path())
            .context("failed to create the capture's scratch directory")?;
        std::fs::create_dir(scratch.path().join("objects"))?;
        give_to(user, &scratch.path().join("objects"))?;
        // Copied while the directory is still the daemon's, so that the agent
        // cannot put a link where the daemon writes.
        if let Some(index) = index {
            let copy = scratch.path().join("index");
            copy_with_mtime(index, &copy).context("failed to copy the index")?;
            give_to(user, &copy)?;
        }
        give_to(user, scratch.path())?;
        Ok(scratch)
    }

    /// A capture that starts from a copy of `index`, or from no index.
    fn capture(&self, index: Option<&Path>) -> Result<Capture<'_>> {
        self.capture_as(self.user, index)
    }

    fn capture_as(&self, user: Option<(u32, u32)>, index: Option<&Path>) -> Result<Capture<'_>> {
        Ok(Capture {
            baseline: self,
            scratch: self.scratch(user, index)?,
            has_index: index.is_some(),
            user,
        })
    }

    /// A git command with the working tree, the private repository, the
    /// scratch directory `scratch` for everything git writes, and paths taken
    /// literally. Objects are read from the private repository and from
    /// `alternates`.
    fn command(&self, user: Option<(u32, u32)>, scratch: &Path, alternates: &[&Path]) -> Command {
        let mut objects = std::ffi::OsString::new();
        for dir in alternates {
            objects.push(dir);
            objects.push(":");
        }
        objects.push(self.repo().join("objects"));
        let mut cmd = self.bare_command(user, scratch);
        cmd.env("GIT_DIR", self.repo())
            .env("GIT_WORK_TREE", &self.worktree)
            .env("GIT_INDEX_FILE", scratch.join("index"))
            .env("GIT_OBJECT_DIRECTORY", scratch.join("objects"))
            .env("GIT_ALTERNATE_OBJECT_DIRECTORIES", objects);
        cmd
    }

    /// A git command as `user`, in the working tree, with no system or user
    /// configuration and `scratch` as its home.
    fn bare_command(&self, user: Option<(u32, u32)>, scratch: &Path) -> Command {
        let mut cmd = Command::new("git");
        cmd.env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .env("HOME", scratch)
            .env("XDG_CONFIG_HOME", scratch)
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_LITERAL_PATHSPECS", "1")
            .env("GIT_TERMINAL_PROMPT", "0")
            .env("LC_ALL", "C")
            .current_dir(&self.worktree);
        if let Some((uid, gid)) = user {
            use std::os::unix::process::CommandExt;
            cmd.uid(uid).gid(gid);
        }
        cmd
    }
}

/// One capture: git commands that share an index in a scratch directory of
/// their own, so captures neither wait for nor see each other.
struct Capture<'a> {
    baseline: &'a Baseline,
    scratch: TempDir,
    /// Whether the scratch directory started with an index of the base commit.
    has_index: bool,
    user: Option<(u32, u32)>,
}

impl Capture<'_> {
    fn command(&self, alternates: &[&Path]) -> Command {
        self.baseline
            .command(self.user, self.scratch.path(), alternates)
    }

    fn git(&self, args: &[&str]) -> Result<Vec<u8>> {
        let mut cmd = self.command(&[]);
        cmd.args(args);
        run(cmd, None)
    }

    /// Set the index to the base commit, unless it started so, and add the
    /// untracked files that are not ignored, without their content, so that
    /// `git diff <base>` covers them. Only git's empty blob is written, to the
    /// scratch directory.
    fn stage_working_tree(&self) -> Result<()> {
        if !self.has_index {
            self.git(&["read-tree", &self.baseline.base])?;
        }
        let untracked = self.git(&["ls-files", "-z", "--others", "--exclude-standard"])?;
        // A nested repository is listed as a directory: leave it out rather
        // than record another repository's commit.
        let paths: Vec<&[u8]> = split_nul(&untracked)
            .filter(|p| !p.ends_with(b"/"))
            .collect();
        if !paths.is_empty() {
            let mut add = self.command(&[]);
            add.args([
                "add",
                "--intent-to-add",
                "--pathspec-from-file=-",
                "--pathspec-file-nul",
            ]);
            run(add, Some(&paths.join(&0u8))).context("failed to list the new files")?;
        }
        Ok(())
    }
}

/// Give `path` to `user`, if git runs as another user than the daemon; a link
/// is not followed.
fn give_to(user: Option<(u32, u32)>, path: &Path) -> Result<()> {
    if let Some((uid, gid)) = user {
        std::os::unix::fs::lchown(path, Some(uid), Some(gid))
            .with_context(|| format!("failed to hand {} to git's user", path.display()))?;
    }
    Ok(())
}

/// Copy `from` to the new file `to`, for its owner only, with the modification
/// time: git trusts the stat data of a file only if it is older than the index.
fn copy_with_mtime(from: &Path, to: &Path) -> std::io::Result<()> {
    let mut from = File::open(from)?;
    let modified = from.metadata()?.modified()?;
    let mut copy = File::options()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(to)?;
    std::io::copy(&mut from, &mut copy)?;
    copy.set_modified(modified)
}

/// Give the tree at `path`, which only git wrote, to `uid` and `gid`, and take
/// write access away from everyone else; links are not followed.
fn make_read_only(path: &Path, uid: u32, gid: u32) -> std::io::Result<()> {
    let meta = std::fs::symlink_metadata(path)?;
    if meta.file_type().is_symlink() {
        return Ok(());
    }
    std::os::unix::fs::lchown(path, Some(uid), Some(gid))?;
    let mode = if meta.is_dir() {
        for entry in std::fs::read_dir(path)? {
            make_read_only(&entry?.path(), uid, gid)?;
        }
        0o755
    } else {
        0o444
    };
    std::fs::set_permissions(path, std::fs::Permissions::from_mode(mode))
}

/// A full object ID, SHA-1 or SHA-256.
fn is_object_id(text: &str) -> bool {
    matches!(text.len(), 40 | 64) && text.bytes().all(|b| b.is_ascii_hexdigit())
}

/// A ref name under `refs/` that is a path below `.git`.
fn is_branch_like_ref(name: &str) -> bool {
    name.starts_with("refs/")
        && name
            .split('/')
            .all(|part| !part.is_empty() && part != "." && part != "..")
        && !name.bytes().any(|b| b.is_ascii_control() || b == b'\\')
}

/// The object ID of `name` in the content of a `packed-refs` file.
fn packed_ref(packed: &[u8], name: &str) -> Option<String> {
    String::from_utf8_lossy(packed).lines().find_map(|line| {
        let (id, ref_name) = line.split_once(' ')?;
        (ref_name == name && is_object_id(id)).then(|| id.to_string())
    })
}

/// Run a command, feeding it `stdin`, and return its standard output.
fn run(mut cmd: Command, stdin: Option<&[u8]>) -> Result<Vec<u8>> {
    let args: Vec<String> = cmd
        .get_args()
        .map(OsStr::to_string_lossy)
        .map(|a| a.into_owned())
        .collect();
    let mut child = cmd
        .stdin(if stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("failed to run git {}", args.join(" ")))?;
    if let Some(input) = stdin {
        child
            .stdin
            .take()
            .expect("stdin is piped")
            .write_all(input)
            .with_context(|| format!("failed to write to git {}", args.join(" ")))?;
    }
    let output = child.wait_with_output()?;
    if !output.status.success() {
        bail!(
            "git {} failed ({}): {}",
            args.join(" "),
            output.status,
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }
    Ok(output.stdout)
}

fn split_nul(bytes: &[u8]) -> impl Iterator<Item = &[u8]> {
    bytes.split(|&b| b == 0).filter(|s| !s.is_empty())
}

fn lossy(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

/// A numstat count; `-` for a binary file counts as 0.
fn parse_count(field: &[u8]) -> u32 {
    std::str::from_utf8(field)
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(0)
}

#[cfg(test)]
mod tests;
