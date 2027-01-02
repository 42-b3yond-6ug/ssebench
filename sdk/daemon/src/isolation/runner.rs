use std::ffi::OsStr;
use std::fs;
use std::io;
use std::iter;
use std::os::unix::fs::{DirBuilderExt, MetadataExt, PermissionsExt, lchown};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result, bail};

use super::account::Account;
use super::exec::{LineReader, kill_all_processes_of, run_captured_reading, run_captured_within};
use super::fs::{
    Owner, chmod_dir, copy_file, copy_tree, cut_deep_folders, remove_owned_by, remove_tree,
    strip_other_write, tree_state, write_new_file,
};
use super::state::{SHARED_DIRS, remove_state_of};
use super::task_files::TaskFiles;
use crate::util::{ScriptOutput, log_script};

/// Name of the root-only store of support directories in the scratch root.
const PRISTINE: &str = "pristine";

/// Name of the directory in the scratch root that [`discard`] empties.
const TRASH: &str = "trash";

/// How long a check waits until what an earlier one left is removed.
const REMOVAL_WAIT: Duration = Duration::from_secs(5);

/// Where [`TaskFiles`] keeps the support directories for a scratch root.
pub fn pristine_dir(root: &Path) -> PathBuf {
    root.join(PRISTINE)
}

/// The directories below `root`, on its file system, that belong to `uid`, each
/// without those inside it. It looks only inside directories of `root`'s owner,
/// whose depth and names nobody else chooses. Root's services can still remove
/// one of their own meanwhile.
fn folders_of(root: &Path, uid: u32) -> io::Result<Vec<PathBuf>> {
    let top = fs::symlink_metadata(root)?;
    let (mut folders, mut pending) = (Vec::new(), vec![root.to_path_buf()]);
    while let Some(dir) = pending.pop() {
        let entries = match fs::read_dir(&dir) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            entries => entries?,
        };
        for entry in entries {
            let entry = entry?;
            if !entry.file_type()?.is_dir() {
                continue;
            }
            let metadata = match entry.metadata() {
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                metadata => metadata?,
            };
            if metadata.dev() != top.dev() {
                continue;
            }
            if metadata.uid() == uid {
                folders.push(entry.path());
            } else if metadata.uid() == top.uid() {
                pending.push(entry.path());
            }
        }
    }
    Ok(folders)
}

/// A directory name that code in a check cannot predict, so the name of its
/// home or workspace tells it nothing about which check it is.
fn random_name(prefix: &str) -> String {
    random_name_of(prefix, 16)
}

fn random_name_of(prefix: &str, len: usize) -> String {
    let mut bytes = vec![0u8; len];
    // SAFETY: the buffer is writable for its length.
    let n = unsafe { libc::getrandom(bytes.as_mut_ptr().cast(), bytes.len(), 0) };
    assert_eq!(n, bytes.len() as isize, "getrandom failed");
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    format!("{prefix}-{hex}")
}

/// Remove `path`, which code in a check could write to, from the scratch root
/// `root` or the shared directory for temporary files.
///
/// A check can make far more files than can be removed in the time it had. It
/// is moved where only the daemon can reach it, and a removal that takes longer
/// than `wait` goes on in the background, so it does not use up the time in
/// which the run has to be graded.
fn discard(path: &Path, root: &Path, wait: Duration) -> io::Result<()> {
    let trash = root.join(TRASH);
    match fs::DirBuilder::new().mode(0o700).create(&trash) {
        Err(e) if e.kind() != io::ErrorKind::AlreadyExists => return Err(e),
        _ => {}
    }
    let moved = trash.join(random_name("old"));
    match fs::rename(path, &moved) {
        Ok(()) => {}
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        // On another file system it can only be removed in its place.
        Err(_) => return remove_tree(path),
    }
    let (done, removed) = mpsc::channel();
    thread::spawn(move || done.send(remove_tree(&moved)));
    removed.recv_timeout(wait).unwrap_or_else(|_| {
        log::warn!("Still removing what a check left in {}", path.display());
        Ok(())
    })
}

/// Where each session's `TMPDIR` is made. Test suites bind Unix sockets below
/// `TMPDIR`, and `sun_path` holds 107 bytes: cpython's multiprocessing binds
/// `<TMPDIR>/test_python_XXXXXXXX/tmpXXXXXXXX/pymp-XXXXXXXX/listener-XXXXXXXX`,
/// 65 bytes past `TMPDIR`, which a directory in the scratch root's random-named
/// home leaves no room for.
const TMP_ROOT: &str = "/tmp";

/// Random bytes in the name of a session's `TMPDIR`: unpredictable, so it
/// tells a check nothing about the session and cannot be claimed beforehand,
/// and short, for the reason in [`TMP_ROOT`].
const TMP_NAME_BYTES: usize = 6;

/// The Gradle home that each session starts from, made by the tool layer
/// (`images/common/gradle-home.sh`) when the image has a shared Gradle home.
const GRADLE_HOME_TEMPLATE: &str = "/etc/ssebench/gradle-home";

/// Where the runner's builds find what the case image's Gradle builds
/// fetched: the cache of the image's own Gradle home (`GRADLE_USER_HOME` in
/// the daemon's environment), which the runner can read but not write.
fn gradle_read_only_cache() -> Option<PathBuf> {
    std::env::var_os("GRADLE_USER_HOME")
        .filter(|home| !home.is_empty())
        .map(|home| PathBuf::from(home).join("caches"))
}

/// Writes the time $1 where Go's own `go clean -testcache` does, if the
/// session has a Go build cache: no test result from before it counts.
const EXPIRE_GO_TESTS: &str = r#"
[ -d "$GOCACHE" ] || exit 0
rm -rf "$GOCACHE/testexpire.txt" && echo "$1" > "$GOCACHE/testexpire.txt"
"#;

/// Runs the task's scripts as the unprivileged runner account.
///
/// Each check gets a workspace in the scratch root: a private copy of what it
/// needs, owned by the runner. The scratch root is `root:<runner group>` with
/// mode 0710, so the runner can reach its workspaces and nobody else, the
/// agent included, can. Root prepares a workspace before the check and reads
/// its output after every process of the runner has been killed.
///
/// A session is the runner's home directory, with the build caches that the
/// checks share. Grading starts a new session, so nothing that code run
/// during `test_patch` left behind (a cache entry, a file in a support
/// directory, a process) takes part in grading.
pub struct TaskRunner {
    account: Option<Account>,
    root: PathBuf,
    task_files: Option<TaskFiles>,
    home: PathBuf,
    /// Where [`TaskRunner::session_copy`] makes its workspaces, and the
    /// [`tree_state`] of the project that the path stands for.
    shared: Option<(u64, PathBuf)>,
    tmp_root: PathBuf,
    tmp: PathBuf,
    gradle_template: PathBuf,
    gradle_cache: Option<PathBuf>,
    /// The users whose work [`TaskRunner::seal`] has ended, none before it: no
    /// check runs next to a process of theirs.
    sealed: Vec<Account>,
}

/// A check's private directory; removed when dropped.
#[derive(Debug)]
pub struct Workspace {
    /// The scratch root it is in.
    root: PathBuf,
    path: PathBuf,
    /// Where [`TaskRunner::put_back`] moves it: the path it was made at.
    made_at: PathBuf,
}

impl Workspace {
    fn at(root: &Path, path: PathBuf) -> Self {
        Self {
            root: root.to_path_buf(),
            made_at: path.clone(),
            path,
        }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Where the project copy goes; checks run with this as their directory.
    pub fn src(&self) -> PathBuf {
        self.path.join("src")
    }
}

fn is_go_source(name: &OsStr) -> bool {
    Path::new(name).extension() == Some(OsStr::new("go"))
}

/// Create the directory `path`, which must not exist, for the daemon alone.
fn create_private_dir(path: &Path) -> Result<()> {
    fs::create_dir(path).with_context(|| format!("failed to create {}", path.display()))?;
    fs::set_permissions(path, fs::Permissions::from_mode(0o700))?;
    Ok(())
}

impl Drop for Workspace {
    fn drop(&mut self) {
        if let Err(e) = discard(&self.path, &self.root, REMOVAL_WAIT) {
            log::warn!("failed to remove workspace {}: {e}", self.path.display());
        }
    }
}

impl Drop for TaskRunner {
    fn drop(&mut self) {
        if let Err(e) = self.remove_tmp() {
            log::warn!("{e:#}");
        }
    }
}

impl TaskRunner {
    /// Run checks as `account`, in workspaces under `root`. The daemon must
    /// run as root.
    pub fn privileged(account: Account, root: &Path, task_files: TaskFiles) -> Result<Self> {
        if account.is_privileged_or_self() {
            bail!(
                "the task runner account {} (uid {}) must be an unprivileged user other than the daemon's",
                account.name,
                account.uid
            );
        }
        kill_all_processes_of(&[&account])?;
        fs::create_dir_all(root)?;
        lchown(root, Some(0), Some(account.gid))?;
        fs::set_permissions(root, fs::Permissions::from_mode(0o710))?;
        task_files
            .apply(&account)
            .context("failed to share the task files with the runner")?;
        let mut runner = Self {
            account: Some(account),
            root: root.to_path_buf(),
            task_files: Some(task_files),
            home: PathBuf::new(),
            shared: None,
            tmp_root: PathBuf::from(TMP_ROOT),
            tmp: PathBuf::new(),
            gradle_template: PathBuf::from(GRADLE_HOME_TEMPLATE),
            gradle_cache: gradle_read_only_cache(),
            sealed: Vec::new(),
        };
        runner.new_session()?;
        Ok(runner)
    }

    /// Run checks as the daemon's own user, for a daemon that is not root
    /// (tests and local development). Nothing is isolated, and the `TMPDIR`
    /// is made in `root`, so a daemon that is killed leaves none in /tmp.
    pub fn unprivileged(root: &Path) -> Result<Self> {
        fs::create_dir_all(root)?;
        let mut runner = Self {
            account: None,
            root: root.to_path_buf(),
            task_files: None,
            home: PathBuf::new(),
            shared: None,
            tmp_root: root.to_path_buf(),
            tmp: PathBuf::new(),
            gradle_template: PathBuf::from(GRADLE_HOME_TEMPLATE),
            gradle_cache: gradle_read_only_cache(),
            sealed: Vec::new(),
        };
        runner.new_session()?;
        Ok(runner)
    }

    pub fn account(&self) -> Option<&Account> {
        self.account.as_ref()
    }

    pub fn home(&self) -> &Path {
        &self.home
    }

    /// The session's `TMPDIR`.
    pub fn tmp(&self) -> &Path {
        &self.tmp
    }

    fn owner(&self) -> Option<Owner> {
        self.account.as_ref().map(|a| (a.uid, a.gid))
    }

    /// Start over: kill the runner's processes, remove what they left in the
    /// shared temporary directories and their IPC objects, every workspace,
    /// the home directory and the `TMPDIR`, restore the support directories,
    /// and make a new home, with a Gradle home made from the image's template,
    /// and a new `TMPDIR`. Workspaces handed out before must not be used
    /// afterwards.
    pub fn new_session(&mut self) -> Result<()> {
        if let Some(account) = &self.account {
            kill_all_processes_of(&[account])?;
            self.cut_deep_folders_in(&[]);
            remove_state_of(account.uid, &[])
                .context("failed to remove what the task runner left behind")?;
        }
        for entry in fs::read_dir(&self.root)? {
            let entry = entry?;
            let name = entry.file_name();
            if name != PRISTINE && name != TRASH {
                self.discard(&entry.path())?;
            }
        }
        self.remove_tmp()?;
        if let Some(files) = &self.task_files {
            files.restore(self.owner())?;
        }
        let home = self.root.join(random_name("home"));
        self.make_dir(&home)?;
        if self.gradle_template.is_dir() {
            copy_tree(&self.gradle_template, &home.join(".gradle"), self.owner())
                .context("failed to make the runner's Gradle home")?;
        }
        self.home = home;
        self.shared = None;
        self.tmp = self.make_tmp(std::iter::repeat_with(|| {
            random_name_of("sse", TMP_NAME_BYTES)
        }))?;
        Ok(())
    }

    /// Make the session's `TMPDIR` in the shared, sticky [`TMP_ROOT`] under
    /// the first of `names` that nobody has taken: created exclusively, so a
    /// directory or link the agent put there first is never used, then given
    /// to the runner. The sticky bit keeps others from replacing it once made.
    fn make_tmp(&self, names: impl Iterator<Item = String>) -> Result<PathBuf> {
        for name in names.take(16) {
            let path = self.tmp_root.join(name);
            match fs::DirBuilder::new().mode(0o700).create(&path) {
                Ok(()) => {}
                Err(e) if e.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(e) => {
                    return Err(e).with_context(|| format!("failed to create {}", path.display()));
                }
            }
            if let Some((uid, gid)) = self.owner() {
                lchown(&path, Some(uid), Some(gid))?;
            }
            self.check_tmp(&path)?;
            return Ok(path);
        }
        bail!(
            "no free name for a temporary directory in {}",
            self.tmp_root.display()
        )
    }

    /// The session's `TMPDIR` must be a directory, not a link, that only the
    /// runner can use.
    fn check_tmp(&self, path: &Path) -> Result<()> {
        let meta = fs::symlink_metadata(path)
            .with_context(|| format!("the runner's TMPDIR {} is gone", path.display()))?;
        // SAFETY: geteuid has no preconditions.
        let uid = self
            .owner()
            .map_or_else(|| unsafe { libc::geteuid() }, |(uid, _)| uid);
        if !meta.file_type().is_dir() || meta.uid() != uid || meta.mode() & 0o7777 != 0o700 {
            bail!(
                "the runner's TMPDIR {} is not a directory of uid {uid} with mode 0700",
                path.display()
            );
        }
        Ok(())
    }

    /// Make `dirs` and the shared directories shallow enough for the daemon to
    /// walk. It removes its own without walking them.
    fn cut_deep_folders_in(&self, dirs: &[&Path]) {
        let mut roots = dirs.to_vec();
        roots.extend(SHARED_DIRS.map(Path::new));
        if let Err(e) = cut_deep_folders(&roots) {
            log::warn!("Very deep folders may be left: {e}");
        }
    }

    fn remove_tmp(&self) -> Result<()> {
        if self.tmp.as_os_str().is_empty() {
            return Ok(());
        }
        self.discard(&self.tmp)
    }

    fn discard(&self, path: &Path) -> Result<()> {
        discard(path, &self.root, REMOVAL_WAIT)
            .with_context(|| format!("failed to remove {}", path.display()))
    }

    /// Close the directories of `users`, the agent and whoever else worked in
    /// its phase, to the runner for good, once that phase has ended and the
    /// processes of all of them and of the runner are gone: remove what the
    /// runner owns in `dirs`, take write access for others away below them
    /// and close each to everyone but its owner, so a check that grades can
    /// neither read, find nor leave anything there; and remove what the users
    /// left in the shared temporary directories and their IPC objects, which
    /// the runner could otherwise write to, but nothing in `dirs`, the
    /// archive among them, or in `kept`, which the runner cannot enter, and
    /// the session's `TMPDIR`. Links are not followed. Checks need a new
    /// session afterwards.
    pub fn seal(&mut self, dirs: &[&Path], kept: &[&Path], users: &[&Account]) -> Result<()> {
        let Some(account) = &self.account else {
            return Ok(());
        };
        self.sealed = users.iter().map(|&user| user.clone()).collect();
        let everyone: Vec<_> = iter::once(account).chain(users.iter().copied()).collect();
        self.cut_deep_folders_in(dirs);
        let kept: Vec<_> = dirs.iter().chain(kept).copied().collect();
        for user in everyone {
            remove_state_of(user.uid, &kept)
                .with_context(|| format!("failed to remove what {} left behind", user.name))?;
        }
        self.remove_tmp()?;
        // An agent's image can give the agent more, such as the /app of its wrapper.
        let mut others = Vec::new();
        for user in users {
            others.extend(
                folders_of(Path::new("/"), user.uid)
                    .with_context(|| format!("failed to look for directories of {}", user.name))?,
            );
        }
        let others = others.iter().map(PathBuf::as_path);
        let others: Vec<_> = others.filter(|dir| !dirs.contains(dir)).collect();
        self.cut_deep_folders_in(&others);
        for dir in dirs.iter().copied().chain(others) {
            remove_owned_by(dir, account.uid)
                .and_then(|()| strip_other_write(dir))
                .and_then(|()| chmod_dir(dir, 0o700))
                .with_context(|| format!("failed to close {} to the task runner", dir.display()))?;
        }
        Ok(())
    }

    /// A new, empty workspace owned by the runner.
    pub fn workspace(&mut self) -> Result<Workspace> {
        let path = self.root.join(random_name("work"));
        self.make_dir(&path)?;
        Ok(Workspace::at(&self.root, path))
    }

    /// A new workspace with a copy of the project at `source`, at the same path
    /// in a session until a file that is not Go source changes. The path is part
    /// of the key under which Go caches what it compiles, so at a new path it
    /// compiles the project and its vendored dependencies again. At the same
    /// path it does not notice a change in a file that C or assembly code
    /// includes from outside its own package's directory; such a file that the
    /// build script makes from Go source goes unnoticed here, too. An earlier
    /// workspace there that was not [set aside](TaskRunner::set_aside) is
    /// removed.
    pub fn session_copy(&mut self, source: &Path) -> Result<Workspace> {
        // Read before the copy is made, so that the next check sees a change
        // that comes in between.
        let state = tree_state(source, is_go_source)
            .with_context(|| format!("failed to read {}", source.display()))?;
        let path = match &self.shared {
            Some((same, path)) if *same == state => path.clone(),
            _ => self.root.join(random_name("work")),
        };
        self.shared = Some((state, path.clone()));
        if let Err(e) = self.clear_session_path(&path) {
            log::warn!("This check compiles everything again: {e:#}");
            let workspace = self.workspace()?;
            self.copy_source(source, &workspace)?;
            return Ok(workspace);
        }
        // Code of an earlier check may know the path, so the runner gets the
        // directory only once the copy in it is complete.
        create_private_dir(&path)?;
        let workspace = Workspace::at(&self.root, path);
        self.copy_source(source, &workspace)?;
        self.give(workspace.path())?;
        Ok(workspace)
    }

    fn clear_session_path(&self, path: &Path) -> Result<()> {
        self.discard(path)?;
        // At a known path Go would also report the last result of a test
        // whose code did not change instead of running it.
        let now = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
        let mut cmd = self.command("sh");
        cmd.args(["-c", EXPIRE_GO_TESTS, "sh", &now.to_string()])
            .current_dir(&self.home);
        let limit = Some(Duration::from_secs(10));
        let (output, _) = run_captured_within(cmd, self.account.as_ref(), limit)?;
        if !output.success() {
            bail!("failed to expire Go's test results: {}", output.stderr);
        }
        Ok(())
    }

    /// Move a workspace out of the way of the next one at its path. Nothing
    /// can run in it until it is [put back](TaskRunner::put_back).
    pub fn set_aside(&self, workspace: &mut Workspace) -> Result<()> {
        self.move_to(workspace, self.root.join(random_name("aside")))
    }

    /// Move a workspace back to the path it was made at, which what was built
    /// in it may contain.
    pub fn put_back(&self, workspace: &mut Workspace) -> Result<()> {
        if workspace.path != workspace.made_at {
            self.discard(&workspace.made_at)?;
        }
        self.move_to(workspace, workspace.made_at.clone())
    }

    fn move_to(&self, workspace: &mut Workspace, path: PathBuf) -> Result<()> {
        if workspace.path != path {
            fs::rename(&workspace.path, &path)
                .with_context(|| format!("failed to move {}", workspace.path.display()))?;
            workspace.path = path;
        }
        Ok(())
    }

    /// A new, empty directory that only root can enter, for preparing what a
    /// workspace gets; removed when dropped.
    pub fn private_dir(&mut self) -> Result<Workspace> {
        let path = self.root.join(random_name("prep"));
        create_private_dir(&path)?;
        Ok(Workspace::at(&self.root, path))
    }

    /// Copy the project at `source` into the workspace's `src`.
    pub fn copy_source(&self, source: &Path, workspace: &Workspace) -> Result<PathBuf> {
        let dst = workspace.src();
        copy_tree(source, &dst, self.owner())
            .with_context(|| format!("failed to copy {}", source.display()))?;
        Ok(dst)
    }

    /// Copy a root-only directory into a workspace for one check.
    pub fn stage_dir(&self, source: &Path, dst: &Path) -> Result<()> {
        self.make_parents(dst)?;
        copy_tree(source, dst, self.owner())
            .with_context(|| format!("failed to stage {}", source.display()))
    }

    /// Copy a root-only file into a workspace for one check.
    pub fn stage_file(&self, source: &Path, dst: &Path, mode: u32) -> Result<()> {
        self.make_parents(dst)?;
        copy_file(source, dst, mode, self.owner())
            .with_context(|| format!("failed to stage {}", source.display()))
    }

    /// Write `content` to a new file in a workspace for one check.
    pub fn stage_bytes(&self, content: &[u8], dst: &Path, mode: u32) -> Result<()> {
        self.make_parents(dst)?;
        write_new_file(dst, content, mode, self.owner())
            .with_context(|| format!("failed to write {}", dst.display()))
    }

    /// A command that runs as the runner, in its session.
    pub fn command(&self, program: impl AsRef<OsStr>) -> Command {
        let mut cmd = Command::new(program);
        let cache = self.home.join(".cache");
        // XDG_RUNTIME_DIR is where .NET keeps its user-scoped named mutexes;
        // without it, .NET 8 uses the runner's home in /etc/passwd, which
        // does not exist, and every dotnet command fails. It must be a
        // directory of the user's own with mode 0700, which TMPDIR is.
        cmd.env_remove("SSE_ADMIN_SOCKET")
            .env("HOME", &self.home)
            .env("TMPDIR", &self.tmp)
            .env("XDG_RUNTIME_DIR", &self.tmp)
            .env("XDG_CACHE_HOME", &cache)
            .env("GOCACHE", cache.join("go-build"))
            .env("CCACHE_DIR", self.home.join(".ccache"))
            .env("GRADLE_USER_HOME", self.home.join(".gradle"));
        if let Some(cache) = &self.gradle_cache {
            cmd.env("GRADLE_RO_DEP_CACHE", cache);
        }
        if let Some(account) = &self.account {
            cmd.uid(account.uid)
                .gid(account.gid)
                .env("USER", &account.name)
                .env("LOGNAME", &account.name);
        }
        cmd
    }

    /// Run a command from [`TaskRunner::command`], then kill every process of
    /// the runner, and log the result to the results directory.
    pub fn run(&self, cmd: Command) -> Result<ScriptOutput> {
        self.run_within(cmd, None).map(|(output, _)| output)
    }

    /// [`TaskRunner::run`], with every process of the command killed once it
    /// has run for `limit`. Also returns whether it was killed for that.
    pub fn run_within(
        &self,
        cmd: Command,
        limit: Option<std::time::Duration>,
    ) -> Result<(ScriptOutput, bool)> {
        self.run_reading(cmd, limit, None)
    }

    /// [`TaskRunner::run_within`], with readers as [`run_captured_reading`]
    /// takes them.
    pub fn run_reading(
        &self,
        cmd: Command,
        limit: Option<std::time::Duration>,
        readers: Option<[LineReader; 2]>,
    ) -> Result<(ScriptOutput, bool)> {
        self.check_tmp(&self.tmp)?;
        if let (Some(account), false) = (&self.account, self.sealed.is_empty()) {
            let everyone: Vec<_> = iter::once(account).chain(&self.sealed).collect();
            kill_all_processes_of(&everyone)?;
        }
        let description = format!("{cmd:?}");
        let (output, timed_out) = run_captured_reading(cmd, self.account.as_ref(), limit, readers)
            .with_context(|| format!("failed to run {description}"))?;
        log_script(&description, &output);
        Ok((output, timed_out))
    }

    fn make_dir(&self, path: &Path) -> Result<()> {
        create_private_dir(path)?;
        self.give(path)
    }

    fn give(&self, path: &Path) -> Result<()> {
        if let Some((uid, gid)) = self.owner() {
            lchown(path, Some(uid), Some(gid))?;
        }
        Ok(())
    }

    fn make_parents(&self, path: &Path) -> io::Result<()> {
        let Some(parent) = path.parent() else {
            return Ok(());
        };
        if parent.exists() {
            return Ok(());
        }
        self.make_parents(parent)?;
        fs::create_dir(parent)?;
        if let Some((uid, gid)) = self.owner() {
            lchown(parent, Some(uid), Some(gid))?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use std::time::Instant;

    use super::*;
    use crate::isolation::account::effective_uid;

    #[test]
    fn the_folders_of_a_user_are_its_directories_and_no_links() {
        let tmp = tempfile::tempdir().unwrap();
        let app = tmp.path().join("app");
        fs::create_dir_all(app.join("nested")).unwrap();
        fs::write(tmp.path().join("file"), "").unwrap();
        std::os::unix::fs::symlink(&app, tmp.path().join("link")).unwrap();

        let own = effective_uid();
        assert_eq!(folders_of(tmp.path(), own).unwrap(), [app]);
        assert!(folders_of(tmp.path(), own + 1).unwrap().is_empty());
    }

    #[test]
    fn workspaces_and_sessions() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path().join("scratch");
        let mut runner = TaskRunner::unprivileged(&root).unwrap();
        let first_home = runner.home().to_path_buf();
        let first_tmp = runner.tmp().to_path_buf();

        let source = tmp.path().join("project");
        fs::create_dir(&source).unwrap();
        fs::write(source.join("main.c"), "int main(void) { return 0; }").unwrap();

        let ws = runner.workspace().unwrap();
        let src = runner.copy_source(&source, &ws).unwrap();
        assert!(src.join("main.c").is_file());
        runner
            .stage_file(
                &source.join("main.c"),
                &ws.path().join("in/deep/x.c"),
                0o640,
            )
            .unwrap();
        assert!(ws.path().join("in/deep/x.c").is_file());

        let mut cmd = runner.command("sh");
        cmd.args(["-c", "pwd; echo \"$HOME|$TMPDIR|$GOCACHE\"; ls"])
            .current_dir(&src);
        let out = runner.run(cmd).unwrap();
        assert!(out.success(), "{out:?}");
        let lines: Vec<&str> = out.stdout.lines().collect();
        assert_eq!(lines[0], src.to_str().unwrap());
        let home = first_home.display();
        let tmp_dir = first_tmp.display();
        assert_eq!(lines[1], format!("{home}|{tmp_dir}|{home}/.cache/go-build"));
        assert_eq!(lines[2], "main.c");

        let path = ws.path().to_path_buf();
        drop(ws);
        assert!(!path.exists(), "a dropped workspace is removed");

        let kept = runner.workspace().unwrap();
        runner.new_session().unwrap();
        assert!(
            !kept.path().exists(),
            "a new session removes old workspaces"
        );
        assert!(!first_home.exists());
        assert_ne!(runner.home(), first_home);
        assert!(!first_tmp.exists(), "a new session removes the old TMPDIR");
        assert_ne!(runner.tmp(), first_tmp);
        assert!(runner.tmp().is_dir());
    }

    #[test]
    fn a_removal_that_takes_long_goes_on_out_of_reach() {
        let tmp = tempfile::tempdir().unwrap();
        let (root, left) = (tmp.path(), tmp.path().join("left"));
        let trash = root.join(TRASH);
        for i in 0..2_000 {
            fs::create_dir_all(left.join(i.to_string())).unwrap();
        }
        discard(&left, root, Duration::ZERO).unwrap();
        assert!(!left.exists(), "the next check finds nothing at the path");
        assert_eq!(fs::metadata(&trash).unwrap().mode() & 0o777, 0o700);

        let deadline = Instant::now() + Duration::from_secs(60);
        while fs::read_dir(&trash).unwrap().next().is_some() {
            assert!(Instant::now() < deadline, "nothing removes it");
            thread::sleep(Duration::from_millis(10));
        }
        discard(&left, root, REMOVAL_WAIT).unwrap();
    }

    /// A runner and a project to copy.
    fn runner_and_project(tmp: &Path) -> (TaskRunner, PathBuf) {
        let project = tmp.join("project");
        fs::create_dir(&project).unwrap();
        fs::write(project.join("main.go"), "package main\n").unwrap();
        let runner = TaskRunner::unprivileged(&tmp.join("scratch")).unwrap();
        (runner, project)
    }

    #[test]
    fn session_copies_share_a_path_that_no_other_session_has() {
        let tmp = tempfile::tempdir().unwrap();
        let (mut runner, project) = runner_and_project(tmp.path());

        let mut first = runner.session_copy(&project).unwrap();
        let path = first.path().to_path_buf();
        fs::write(path.join("built"), "").unwrap();
        runner.set_aside(&mut first).unwrap();
        // One that could not be removed gives way to the next.
        let left = runner.session_copy(&project).unwrap();
        fs::write(path.join("built"), "").unwrap();
        std::mem::forget(left);
        let second = runner.session_copy(&project).unwrap();
        assert_eq!(second.path(), path);
        assert!(second.src().join("main.go").is_file());
        assert!(!path.join("built").exists(), "each one is a new copy");
        assert!(first.path().join("built").is_file());
        assert_ne!(runner.workspace().unwrap().path(), path);

        runner.put_back(&mut first).unwrap();
        assert_eq!(first.path(), path);
        assert!(path.join("built").is_file());
        drop(first);
        assert!(!path.exists());

        runner.new_session().unwrap();
        assert_ne!(runner.session_copy(&project).unwrap().path(), path);
    }

    #[test]
    fn a_change_outside_go_source_moves_the_session_copies() {
        let tmp = tempfile::tempdir().unwrap();
        let (mut runner, project) = runner_and_project(tmp.path());
        // The name of a directory says nothing about what is in it.
        let include = project.join("nats.go/include");
        fs::create_dir_all(&include).unwrap();
        let header = include.join("h.h");
        fs::write(&header, "#define VALUE 1\n").unwrap();
        fs::create_dir(project.join(".git")).unwrap();
        let mut next = || {
            let copy = runner.session_copy(&project).unwrap();
            copy.path().to_path_buf()
        };

        let mut path = next();
        fs::write(project.join("main.go"), "package main // changed\n").unwrap();
        fs::create_dir(project.join("new")).unwrap();
        fs::write(project.join("new/new.go"), "package new\n").unwrap();
        fs::write(project.join(".git/index"), "").unwrap();
        assert_eq!(next(), path, "Go notices these itself");

        let link = project.join("link.h");
        let changes: [(&str, &dyn Fn()); 4] = [
            ("the same size and time", &|| {
                let time = fs::metadata(&header).unwrap().modified().unwrap();
                fs::write(&header, "#define VALUE 2\n").unwrap();
                let file = fs::File::options().write(true).open(&header).unwrap();
                file.set_modified(time).unwrap();
            }),
            ("a new link", &|| {
                std::os::unix::fs::symlink(&header, &link).unwrap();
            }),
            ("another target", &|| {
                fs::remove_file(&link).unwrap();
                std::os::unix::fs::symlink("main.go", &link).unwrap();
            }),
            ("a removed file", &|| fs::remove_file(&link).unwrap()),
        ];
        for (what, change) in changes {
            // Longer than the clock of a file system takes for a step.
            std::thread::sleep(Duration::from_millis(20));
            change();
            let moved = next();
            assert_ne!(moved, path, "{what}");
            assert_eq!(next(), moved, "{what}, then nothing");
            path = moved;
        }
    }

    #[test]
    fn a_session_copy_expires_the_test_results_of_go() {
        let tmp = tempfile::tempdir().unwrap();
        let (mut runner, project) = runner_and_project(tmp.path());
        let cache = runner.home().join(".cache/go-build");
        drop(runner.session_copy(&project).unwrap());
        assert!(!cache.exists(), "a session without Go gets no cache");

        // Whatever an earlier check left there is replaced.
        fs::create_dir_all(cache.join("testexpire.txt")).unwrap();
        let before = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        drop(runner.session_copy(&project).unwrap());
        let written = fs::read_to_string(cache.join("testexpire.txt")).unwrap();
        // Go ignores the file unless it is a number and a line feed.
        let expired: u128 = written.strip_suffix('\n').unwrap().parse().unwrap();
        assert!(expired >= before.as_nanos());
    }

    #[test]
    fn a_session_whose_go_results_cannot_expire_gets_a_path_of_its_own() {
        let tmp = tempfile::tempdir().unwrap();
        let (mut runner, project) = runner_and_project(tmp.path());
        let cache = runner.home().join(".cache/go-build");
        fs::create_dir_all(&cache).unwrap();
        fs::set_permissions(&cache, fs::Permissions::from_mode(0o500)).unwrap();

        let copy = runner.session_copy(&project).unwrap();
        let (_, shared) = runner.shared.clone().unwrap();
        // Root writes there all the same.
        if !cache.join("testexpire.txt").exists() {
            assert_ne!(copy.path(), shared);
        }
        assert!(copy.src().join("main.go").is_file());
        fs::set_permissions(&cache, fs::Permissions::from_mode(0o700)).unwrap();
    }

    #[test]
    fn each_session_gets_a_gradle_home_of_its_own() {
        let tmp = tempfile::tempdir().unwrap();
        let template = tmp.path().join("template");
        fs::create_dir_all(template.join("init.d")).unwrap();
        fs::write(
            template.join("gradle.properties"),
            "org.gradle.daemon=false\n",
        )
        .unwrap();
        std::os::unix::fs::symlink("/opt/gradle/dist", template.join("dist")).unwrap();
        let mut runner = TaskRunner::unprivileged(&tmp.path().join("scratch")).unwrap();
        runner.gradle_template = template;
        runner.gradle_cache = Some(PathBuf::from("/var/cache/gradle/caches"));
        runner.new_session().unwrap();

        let gradle = runner.home().join(".gradle");
        assert_eq!(
            fs::read_to_string(gradle.join("gradle.properties")).unwrap(),
            "org.gradle.daemon=false\n"
        );
        assert_eq!(
            fs::read_link(gradle.join("dist")).unwrap(),
            Path::new("/opt/gradle/dist")
        );
        let mut cmd = runner.command("sh");
        cmd.args(["-c", "echo \"$GRADLE_USER_HOME|$GRADLE_RO_DEP_CACHE\""]);
        let out = runner.run(cmd).unwrap();
        assert_eq!(
            out.stdout.trim(),
            format!("{}|/var/cache/gradle/caches", gradle.display())
        );

        fs::write(gradle.join("init.d/planted.gradle"), "").unwrap();
        runner.new_session().unwrap();
        let next = runner.home().join(".gradle");
        assert!(next.join("gradle.properties").is_file());
        assert!(
            !next.join("init.d/planted.gradle").exists(),
            "a new session starts from the template again"
        );
    }

    #[test]
    fn the_tmpdir_is_short_and_private() {
        let tmp = tempfile::tempdir().unwrap();
        let mut runner = TaskRunner::unprivileged(tmp.path()).unwrap();
        runner.tmp_root = PathBuf::from(TMP_ROOT);
        runner.new_session().unwrap();
        let dir = runner.tmp().to_path_buf();
        assert!(dir.starts_with(TMP_ROOT), "{}", dir.display());
        let meta = fs::symlink_metadata(&dir).unwrap();
        assert!(meta.file_type().is_dir());
        assert_eq!(meta.mode() & 0o7777, 0o700);

        // The deepest socket cpython's test suite binds, with room to spare.
        let parent = dir.join("test_python_r5f_u5bh/tmpy8wb65ls/pymp-k2j3h4g5");
        let socket = parent.join("listener-abcd1234");
        assert!(socket.as_os_str().len() <= 90, "{}", socket.display());
        fs::create_dir_all(&parent).unwrap();
        std::os::unix::net::UnixListener::bind(&socket).unwrap();

        let ws = runner.workspace().unwrap();
        let mut cmd = runner.command("sh");
        cmd.args(["-c", "echo \"$TMPDIR|$XDG_RUNTIME_DIR\""])
            .current_dir(ws.path());
        assert_eq!(
            runner.run(cmd).unwrap().stdout.trim(),
            format!("{0}|{0}", dir.display())
        );
        drop(ws);
        runner.new_session().unwrap();
        assert!(!dir.exists());
    }

    #[test]
    fn a_taken_name_is_never_used() {
        let tmp = tempfile::tempdir().unwrap();
        let mut runner = TaskRunner::unprivileged(&tmp.path().join("scratch")).unwrap();
        runner.remove_tmp().unwrap();
        let shared = tmp.path().join("shared");
        fs::create_dir(&shared).unwrap();
        runner.tmp_root = shared.clone();
        let elsewhere = tmp.path().join("elsewhere");
        fs::create_dir(&elsewhere).unwrap();
        fs::set_permissions(&elsewhere, fs::Permissions::from_mode(0o700)).unwrap();
        fs::create_dir(shared.join("taken")).unwrap();
        std::os::unix::fs::symlink(&elsewhere, shared.join("link")).unwrap();

        let names = ["taken", "link", "free"].map(String::from).into_iter();
        assert_eq!(runner.make_tmp(names).unwrap(), shared.join("free"));
        assert!(
            fs::symlink_metadata(shared.join("link"))
                .unwrap()
                .file_type()
                .is_symlink()
        );
        let names = ["taken", "link"].map(String::from).into_iter();
        assert!(runner.make_tmp(names).is_err());
    }

    #[test]
    fn a_check_refuses_a_replaced_tmpdir() {
        let tmp = tempfile::tempdir().unwrap();
        let mut runner = TaskRunner::unprivileged(&tmp.path().join("scratch")).unwrap();
        runner.remove_tmp().unwrap();
        runner.tmp_root = tmp.path().to_path_buf();
        runner.tmp = runner.make_tmp(["mine".to_string()].into_iter()).unwrap();
        assert!(runner.run(runner.command("true")).is_ok());

        // A link to a directory that would pass in its own right.
        let elsewhere = tmp.path().join("elsewhere");
        fs::create_dir(&elsewhere).unwrap();
        fs::set_permissions(&elsewhere, fs::Permissions::from_mode(0o700)).unwrap();
        fs::remove_dir(runner.tmp()).unwrap();
        std::os::unix::fs::symlink(&elsewhere, runner.tmp()).unwrap();
        assert!(runner.run(runner.command("true")).is_err());

        fs::remove_file(runner.tmp()).unwrap();
        fs::create_dir(runner.tmp()).unwrap();
        fs::set_permissions(runner.tmp(), fs::Permissions::from_mode(0o755)).unwrap();
        assert!(runner.run(runner.command("true")).is_err());
        fs::remove_dir(runner.tmp()).unwrap();
        assert!(
            runner.run(runner.command("true")).is_err(),
            "a sealed session runs nothing"
        );
    }

    #[test]
    fn the_admin_socket_is_not_passed_on() {
        let tmp = tempfile::tempdir().unwrap();
        let runner = TaskRunner::unprivileged(tmp.path()).unwrap();
        let mut cmd = runner.command("sh");
        cmd.args(["-c", "echo \"[${SSE_ADMIN_SOCKET:-}]\""])
            .env("SSE_ADMIN_SOCKET", "/run/ssebench/admin.sock");
        // An explicit env on the returned command wins; the runner's removal
        // covers the variable inherited from the daemon.
        cmd.env_remove("SSE_ADMIN_SOCKET");
        assert_eq!(runner.run(cmd).unwrap().stdout, "[]\n");
        assert!(
            runner
                .command("true")
                .get_envs()
                .any(|(k, v)| k == "SSE_ADMIN_SOCKET" && v.is_none())
        );
    }

    #[test]
    fn refuses_root_and_the_daemon_user_as_runner() {
        let tmp = tempfile::tempdir().unwrap();
        let root = Account {
            name: "root".into(),
            uid: 0,
            gid: 0,
            home: PathBuf::from("/root"),
        };
        let own = Account {
            name: "daemon".into(),
            uid: effective_uid(),
            ..root.clone()
        };
        for account in [root, own] {
            let files = TaskFiles::empty(tmp.path());
            let err = TaskRunner::privileged(account, tmp.path(), files)
                .err()
                .expect("the account is refused");
            assert!(err.to_string().contains("unprivileged user"), "{err}");
        }
    }
}
