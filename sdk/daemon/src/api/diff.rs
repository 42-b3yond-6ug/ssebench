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
//! the graded patch, which is taken separately: a `.gitattributes` the agent
//! edits applies only to the files it also changed, and the live view may miss
//! a file that changes while the index is made. A live capture has a time
//! limit, and those who ask for one while another runs share the next (see
//! [`LiveView`]).
//!
//! When the daemon runs as root, git runs as the owner of the source tree, the
//! agent's user: whatever the agent put in the tree is read with the agent's
//! own permissions, never with the daemon's. The private repository belongs
//! to the daemon and is read-only to the agent's user, so the agent can
//! neither remove it nor change its configuration or the base commit; what
//! git writes during a capture (its index, the empty blob of new files) goes
//! to a scratch directory made for that capture alone.

use std::ffi::OsStr;
use std::fmt;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitStatus, Stdio};
use std::sync::{Arc, OnceLock, mpsc};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow, bail};
use serde::Serialize;
use tempfile::TempDir;

use crate::isolation::{Account, TrackedGroup};

/// `nobody`, which runs nothing else in the container.
const INDEX_USER: (u32, u32) = (65534, 65534);

/// How long a live capture, or making its index, may take.
const LIVE_LIMIT: Duration = Duration::from_secs(60);

/// How much a command may print, so that a capture cannot use up the memory.
const MAX_OUTPUT: u64 = if cfg!(test) { 1 << 24 } else { 1 << 30 };

/// How much of a command's error output is kept.
const MAX_STDERR: u64 = 16 << 10;

/// Marks the error of a step that failed on what the agent left, and not on
/// something the daemon lacks: the run is graded as failed, since an agent
/// could otherwise keep a run that fails from being graded.
#[derive(Debug)]
pub struct Ungradable;

impl fmt::Display for Ungradable {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("the agent's changes cannot be graded")
    }
}

/// Mark `error` as [`Ungradable`], unless the system failed to run the command.
pub fn blame_the_tree(error: anyhow::Error) -> anyhow::Error {
    if error.is::<io::Error>() {
        error
    } else {
        error.context(Ungradable)
    }
}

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

/// The captures of one live route, one at a time.
///
/// Whoever asks while one runs waits without a thread, and then gets a capture
/// that started after they asked; everyone who waited shares it. So however
/// many ask, and however long git takes, tool calls and grading keep theirs.
pub struct LiveView<T> {
    last: tokio::sync::Mutex<Option<(Instant, Shared<T>)>>,
}

type Shared<T> = std::result::Result<Arc<T>, String>;

impl<T: Send + Sync + 'static> LiveView<T> {
    pub const fn new() -> Self {
        Self {
            last: tokio::sync::Mutex::const_new(None),
        }
    }

    /// The result of `take`, which runs on a blocking thread.
    pub async fn get(&'static self, take: fn() -> Result<T>) -> Result<Arc<T>> {
        let asked = Instant::now();
        // In a task of its own: a client that leaves must not free the turn of
        // a capture that still runs.
        let task = actix_web::rt::spawn(async move {
            let mut last = self.last.lock().await;
            match &*last {
                Some((started, result)) if *started >= asked => return result.clone(),
                _ => {}
            }
            let started = Instant::now();
            let result = match actix_web::web::block(take).await {
                Ok(Ok(value)) => Ok(Arc::new(value)),
                Ok(Err(e)) => Err(format!("{e:#}")),
                Err(e) => Err(format!("the capture did not finish: {e}")),
            };
            *last = Some((started, result.clone()));
            result
        });
        task.await
            .map_err(|e| anyhow!("the capture did not finish: {e}"))?
            .map_err(|e| anyhow!(e))
    }
}

/// The account that makes the kept index, to end what still runs as it.
pub fn index_account() -> Account {
    Account {
        name: "nobody".into(),
        uid: INDEX_USER.0,
        gid: INDEX_USER.1,
        home: "/".into(),
    }
}

/// What the agent changed, for grading.
pub struct Changes {
    /// A patch from the base commit to the working tree.
    pub patch: Vec<u8>,
    /// The files in the patch that the base commit does not have.
    pub new_files: Vec<PathBuf>,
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
    /// Only the tree's group can enter it: a proof of concept that reads the
    /// vulnerable source while it is graded could tell the builds apart.
    dir: TempDir,
    worktree: PathBuf,
    base: String,
    /// See [`Baseline::kept_index`].
    index: OnceLock<Option<PathBuf>>,
    live_limit: Duration,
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
        if let Some((_, gid)) = user {
            std::os::unix::fs::chown(dir.path(), None, Some(gid))?;
            std::fs::set_permissions(dir.path(), std::fs::Permissions::from_mode(0o750))?;
        }

        let baseline = Baseline {
            dir,
            worktree: worktree.to_path_buf(),
            base: String::new(),
            index: OnceLock::new(),
            live_limit: LIVE_LIMIT,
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
    /// running agent could put another index in its place. Its group is the
    /// tree's, which can reach the repository. A file that user cannot read
    /// gets no stat data, so every capture reads it.
    fn make_index(&self) -> Result<PathBuf> {
        let capture = self
            .capture_as(self.user.map(|(_, gid)| (INDEX_USER.0, gid)), None)?
            .within(self.live_limit);
        capture.git(&["read-tree", &self.base])?;
        let made = capture.scratch.path().join("index");
        let second = std::fs::metadata(&made)?.ctime();
        // With -q, a file that differs from the commit is not an error.
        capture.git(&["update-index", "-q", "--refresh"])?;
        // Git compares times to the second, so a file that changed in this one
        // can change again and look the same: every capture reads it.
        let entries = capture.git(&["ls-files", "-s", "-z", "--debug"])?;
        let recent = changed_since(&entries, second)?;
        if !recent.is_empty() {
            capture.git_with(&["update-index", "-z", "--index-info"], Some(&recent))?;
        }
        let index = self.dir.path().join("index");
        copy_with_mtime(&made, &index).context("failed to keep the index")?;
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
    /// stat data says. Call it once the agent has ended: it first clears the
    /// tree of what git cannot read. That and the capture have `limit` each.
    /// An error is [`Ungradable`] when the tree is the reason.
    pub fn diff(&self, limit: Duration) -> Result<Changes> {
        self.make_readable(limit);
        let mut capture = self.capture(None)?.within(limit);
        capture.git(&["read-tree", &self.base])?;
        capture.has_index = true;
        self.diff_in(&capture).map_err(blame_the_tree)
    }

    /// Remove the pipes, sockets and devices in the working tree, which git
    /// does not track but would wait for when one has the name of a file it
    /// reads, and let the owner read everything else. Git judges what is left,
    /// so a failure here is not one of the capture.
    fn make_readable(&self, limit: Duration) {
        let mut find = Command::new("find");
        find.env_clear()
            .env("PATH", std::env::var_os("PATH").unwrap_or_default())
            .env("LC_ALL", "C")
            .current_dir("/")
            .arg(&self.worktree)
            // Before find enters the directory.
            .args(["-type", "d", "!", "-perm", "-u=rwx"])
            .args(["-exec", "chmod", "u+rwx", "{}", ";"])
            .args(["-o", "-type", "f", "!", "-perm", "-u=r"])
            .args(["-exec", "chmod", "u+r", "{}", "+"])
            .args(["-o", "(", "-type", "p", "-o", "-type", "s"])
            .args(["-o", "-type", "b", "-o", "-type", "c", ")"])
            .args(["-exec", "rm", "-f", "{}", "+"]);
        if let Some((uid, gid)) = self.user {
            find.uid(uid).gid(gid);
        }
        if let Err(e) = run_until(find, None, Instant::now() + limit) {
            log::warn!("Some of the source tree may be unreadable: {e:#}");
        }
    }

    /// [`Baseline::diff`] for display: git reads only the files whose stat
    /// data differs from the kept index.
    pub fn live_diff(&self) -> Result<Vec<u8>> {
        Ok(self.diff_in(&self.live_capture()?)?.patch)
    }

    fn diff_in(&self, capture: &Capture<'_>) -> Result<Changes> {
        let new_files = capture.stage_working_tree()?;
        let patch = capture.git(&[
            "diff",
            "--binary",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            &self.base,
        ])?;
        Ok(Changes { patch, new_files })
    }

    /// The files [`Baseline::live_diff`] changes, with their line counts, for
    /// display.
    pub fn changed_files(&self) -> Result<Vec<ChangedFile>> {
        let capture = self.live_capture()?;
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
    /// base, from the agent's own repository; empty when it made none, its
    /// repository no longer has them or git needs longer than `limit`.
    pub fn commit_messages(&self, limit: Duration) -> String {
        match self.agent_commits(limit) {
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
    fn agent_commits(&self, limit: Duration) -> Result<String> {
        let Some(head) = self.agent_head() else {
            return Ok(String::new());
        };
        let capture = self.capture(None)?;
        let objects = self.worktree.join(".git").join("objects");
        let mut log = capture.command(&[&objects]);
        log.args(["log", "--no-show-signature", "--format=%H%n%s%n%b%n---"])
            .arg(format!("{}..{head}", self.base));
        run_until(log, None, Instant::now() + limit)
            .map(|out| String::from_utf8_lossy(&out).into_owned())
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
            read.uid(uid).gid(gid);
        }
        run(read, None).ok()
    }

    /// The daemon's folder for the private repository and what git writes,
    /// which the task runner cannot enter.
    pub fn folder(&self) -> &Path {
        self.dir.path()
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

    fn live_capture(&self) -> Result<Capture<'_>> {
        let index = self.kept_index();
        Ok(self.capture(index)?.within(self.live_limit))
    }

    fn capture_as(&self, user: Option<(u32, u32)>, index: Option<&Path>) -> Result<Capture<'_>> {
        Ok(Capture {
            baseline: self,
            scratch: self.scratch(user, index)?,
            has_index: index.is_some(),
            user,
            deadline: None,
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
    /// Whether the index has the base commit.
    has_index: bool,
    user: Option<(u32, u32)>,
    /// When its commands are killed.
    deadline: Option<Instant>,
}

impl Capture<'_> {
    fn command(&self, alternates: &[&Path]) -> Command {
        self.baseline
            .command(self.user, self.scratch.path(), alternates)
    }

    fn within(self, limit: Duration) -> Self {
        Self {
            deadline: Some(Instant::now() + limit),
            ..self
        }
    }

    fn git(&self, args: &[&str]) -> Result<Vec<u8>> {
        self.git_with(args, None)
    }

    fn git_with(&self, args: &[&str], stdin: Option<&[u8]>) -> Result<Vec<u8>> {
        let mut cmd = self.command(&[]);
        cmd.args(args);
        match self.deadline {
            Some(deadline) => run_until(cmd, stdin, deadline),
            None => run(cmd, stdin),
        }
    }

    /// Set the index to the base commit, unless it has it, and add the
    /// untracked files that are not ignored, which it returns, so that
    /// `git diff <base>` covers them. They are added as empty files without
    /// stat data, so the diff reads each from the working tree.
    fn stage_working_tree(&self) -> Result<Vec<PathBuf>> {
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
            let empty = self.git(&["hash-object", "--stdin"])?;
            // Not `git add`, whose time grows with the square of their number.
            let mut entries = Vec::new();
            for path in &paths {
                entries.extend_from_slice(b"100644 ");
                entries.extend_from_slice(empty.trim_ascii());
                entries.push(b'\t');
                entries.extend_from_slice(path);
                entries.push(0);
            }
            self.git_with(&["update-index", "-z", "--index-info"], Some(&entries))
                .context("failed to list the new files")?;
        }
        Ok(paths.into_iter().map(path_of).collect())
    }
}

fn path_of(bytes: &[u8]) -> PathBuf {
    OsStr::from_bytes(bytes).into()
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

/// The entries of `git ls-files -s -z --debug` whose file changed in or after
/// the second `since`, as `git update-index --index-info` takes them: without
/// stat data.
fn changed_since(entries: &[u8], since: i64) -> Result<Vec<u8>> {
    let mut recent = Vec::new();
    let mut rest = entries;
    while !rest.is_empty() {
        // "<mode> <object> <stage>\t<path>\0", then five lines of stat data.
        let end = rest.iter().position(|&b| b == 0);
        let (entry, stat) = rest.split_at(end.context("an entry of the index has no end")? + 1);
        let ctime = stat
            .strip_prefix(b"  ctime: ")
            .and_then(|s| s.split(|&b| b == b':').next())
            .and_then(|s| std::str::from_utf8(s).ok()?.parse::<i64>().ok())
            .context("an entry of the index has no ctime")?;
        if ctime >= since {
            recent.extend_from_slice(entry);
        }
        let lines = stat.iter().enumerate().filter(|(_, b)| **b == b'\n');
        let last = lines.map(|(i, _)| i).nth(4);
        rest = &stat[last.context("an entry of the index has no stat data")? + 1..];
    }
    Ok(recent)
}

/// [`run`], with the command and what it started killed at `deadline` or when
/// it prints more than [`MAX_OUTPUT`].
pub fn run_until(mut cmd: Command, stdin: Option<&[u8]>, deadline: Instant) -> Result<Vec<u8>> {
    let what = describe(&cmd);
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0);
    let (mut child, _group) =
        TrackedGroup::spawn(&mut cmd).with_context(|| format!("failed to run {what}"))?;
    let pid = child.id();
    let input = child.stdin.take().expect("stdin is piped");
    let stdout = child.stdout.take().expect("stdout is piped");
    let mut stderr = child.stderr.take().expect("stderr is piped");
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let (exited, exit) = mpsc::channel::<()>();
    let in_time = std::thread::scope(|s| {
        let watch = s.spawn(move || {
            let left = deadline.saturating_duration_since(Instant::now());
            let in_time = exit.recv_timeout(left) != Err(mpsc::RecvTimeoutError::Timeout);
            if !in_time {
                // SAFETY: kill has no memory-safety preconditions, and the
                // child is not waited for before this thread has ended, so the
                // group is still its own.
                unsafe { libc::kill(-(pid as i32), libc::SIGKILL) };
            }
            in_time
        });
        // Each pipe has a reader or writer of its own, so none fills up. A
        // command that ends early shows in its status, not here.
        s.spawn(move || {
            let mut input = input;
            let _ = input.write_all(stdin.unwrap_or_default());
        });
        s.spawn(|| {
            let _ = (&mut stderr).take(MAX_STDERR).read_to_end(&mut err);
            io::copy(&mut stderr, &mut io::sink())
        });
        // Closes the pipe at the limit, which ends the command.
        let _ = stdout.take(MAX_OUTPUT + 1).read_to_end(&mut out);
        wait_without_reaping(pid);
        drop(exited);
        watch.join().unwrap_or(false)
    });
    let status = child.wait()?;
    if !in_time {
        bail!("{what} took too long");
    }
    if out.len() as u64 > MAX_OUTPUT {
        bail!("{what} printed more than {MAX_OUTPUT} bytes");
    }
    check(&what, status, &err)?;
    Ok(out)
}

/// Wait until the child `pid` has exited, and leave it to be waited for.
fn wait_without_reaping(pid: u32) {
    // SAFETY: info is a plain C struct that waitid fills in.
    unsafe {
        let mut info: libc::siginfo_t = std::mem::zeroed();
        while libc::waitid(libc::P_PID, pid, &mut info, libc::WEXITED | libc::WNOWAIT) == -1
            && std::io::Error::last_os_error().kind() == std::io::ErrorKind::Interrupted
        {}
    }
}

fn describe(cmd: &Command) -> String {
    let args: Vec<_> = cmd.get_args().map(OsStr::to_string_lossy).collect();
    format!("{} {}", cmd.get_program().to_string_lossy(), args.join(" "))
}

fn check(what: &str, status: ExitStatus, stderr: &[u8]) -> Result<()> {
    if !status.success() {
        bail!(
            "{what} failed ({status}): {}",
            String::from_utf8_lossy(stderr).trim()
        );
    }
    Ok(())
}

/// Run a command, feeding it `stdin`, and return its standard output.
fn run(mut cmd: Command, stdin: Option<&[u8]>) -> Result<Vec<u8>> {
    let what = describe(&cmd);
    let mut child = cmd
        .stdin(if stdin.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("failed to run {what}"))?;
    if let Some(input) = stdin {
        child
            .stdin
            .take()
            .expect("stdin is piped")
            .write_all(input)
            .with_context(|| format!("failed to write to {what}"))?;
    }
    let output = child.wait_with_output()?;
    check(&what, output.status, &output.stderr)?;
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
