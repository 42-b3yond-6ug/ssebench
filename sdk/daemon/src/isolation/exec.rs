use std::collections::{BTreeSet, VecDeque};
use std::io::{self, Read};
use std::os::unix::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use super::account::Account;
use crate::util::ScriptOutput;

/// How long to keep reading output after the processes are gone. Only a
/// process that escaped every kill below can hold a pipe open that long.
const OUTPUT_GRACE: Duration = Duration::from_secs(10);

/// How much of each of a command's two streams is kept, in bytes. The agent's
/// code can print without end, and the daemon, the evaluator and the CLI hold
/// the output in memory. No grade depends on what is left out: a script that
/// looks for something in a program's output reads it before the daemon does,
/// and answers with its exit status.
const OUTPUT_LIMIT: usize = 8 * 1024 * 1024;

/// How much of a line a [`LineReader`] gets. The rest of a longer one is skipped.
const LINE_LIMIT: usize = 64 * 1024;

/// Gets every line of a stream as it is read, also those that are not kept.
pub type LineReader = Box<dyn FnMut(&str) + Send>;

/// How often a command with a time limit is checked for having exited.
const POLL_INTERVAL: Duration = Duration::from_millis(50);

/// How long the killed processes of a user may take to end. One that waits for
/// the disk, in the middle of a write, ends only when the disk has answered.
const KILL_LIMIT: Duration = Duration::from_secs(60);

/// How often one [`kill_as`] signals each user.
const KILL_PASSES: usize = 20;

/// The real and saved uid, and the gid, of the kill helper: no account of the
/// images has it, and it is below 65536, which a container with a user
/// namespace maps.
const HELPER_UID: libc::uid_t = 65533;

/// Process groups of children that are still running: the daemon kills them
/// when it stops, since it cannot wait for them.
static LIVE_GROUPS: Mutex<Vec<i32>> = Mutex::new(Vec::new());

/// Set by [`kill_live_groups`]. A tool call that waited for the tool lock
/// would start its child only after the daemon began to stop.
static STOPPING: AtomicBool = AtomicBool::new(false);

/// A child's process group, listed in [`kill_live_groups`] until dropped.
#[derive(Debug)]
pub struct TrackedGroup(i32);

impl TrackedGroup {
    /// Start `cmd`, which must lead its own group (`process_group(0)`) and
    /// which the caller waits for, and track that group.
    ///
    /// Starting and tracking are one step for [`kill_live_groups`]: no child
    /// starts once it has run, so the daemon leaves none when it exits.
    pub fn spawn(cmd: &mut Command) -> io::Result<(Child, Self)> {
        let mut groups = LIVE_GROUPS.lock().unwrap();
        if STOPPING.load(Ordering::SeqCst) {
            return Err(io::Error::other("the daemon is stopping"));
        }
        let child = cmd.spawn()?;
        let pgid = child.id() as i32;
        groups.push(pgid);
        Ok((child, Self(pgid)))
    }
}

impl Drop for TrackedGroup {
    fn drop(&mut self) {
        let mut groups = LIVE_GROUPS.lock().unwrap();
        if let Some(i) = groups.iter().position(|g| *g == self.0) {
            groups.swap_remove(i);
        }
    }
}

/// Kill every tracked process group. The waiters see their children exit.
pub fn kill_live_groups() {
    let groups = LIVE_GROUPS.lock().unwrap();
    STOPPING.store(true, Ordering::SeqCst);
    for pgid in groups.iter() {
        // SAFETY: see kill_process_group.
        unsafe {
            libc::kill(-pgid, libc::SIGKILL);
        }
    }
}

/// How long [`spawn`] keeps trying a script that is "busy".
const BUSY_RETRIES: u32 = 50;
const BUSY_WAIT: Duration = Duration::from_millis(10);

/// Start `cmd`. A script that root has just staged can be "busy" for a moment
/// (ETXTBSY): a process that another thread forks while the script was open
/// for writing holds that descriptor until it execs. Once that exec happens
/// the script can run, so a busy script is tried again.
fn spawn(cmd: &mut Command) -> io::Result<(Child, TrackedGroup)> {
    let mut tries = 0;
    loop {
        match TrackedGroup::spawn(cmd) {
            Err(e) if e.raw_os_error() == Some(libc::ETXTBSY) && tries < BUSY_RETRIES => {
                tries += 1;
                thread::sleep(BUSY_WAIT);
            }
            result => return result,
        }
    }
}

/// Run `cmd` to completion and capture its output, without the middle of a
/// stream longer than [`OUTPUT_LIMIT`].
///
/// The command runs in a new process group with stdin closed. Once it exits,
/// everything it left behind is killed before the output is collected: its
/// process group and, when `reap` is given, every process of that user, since
/// code that daemonises leaves the group. So no process of the check can still
/// write to the output, or to anything else, after this returns.
pub fn run_captured(cmd: Command, reap: Option<&Account>) -> io::Result<ScriptOutput> {
    run_captured_within(cmd, reap, None).map(|(output, _)| output)
}

/// [`run_captured`], with the command killed once it has run for `limit`.
/// Also returns whether it was killed for that.
pub fn run_captured_within(
    cmd: Command,
    reap: Option<&Account>,
    limit: Option<Duration>,
) -> io::Result<(ScriptOutput, bool)> {
    run_captured_reading(cmd, reap, limit, None)
}

/// [`run_captured_within`], with a reader for the lines of standard output and
/// one for those of standard error.
pub fn run_captured_reading(
    mut cmd: Command,
    reap: Option<&Account>,
    limit: Option<Duration>,
    readers: Option<[LineReader; 2]>,
) -> io::Result<(ScriptOutput, bool)> {
    let [read_stdout, read_stderr] = readers.map_or([None, None], |r| r.map(Some));
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .process_group(0);
    let (mut child, _group) = spawn(&mut cmd)?;
    let stdout = child.stdout.take().map(|pipe| drain(pipe, read_stdout));
    let stderr = child.stderr.take().map(|pipe| drain(pipe, read_stderr));

    let (status, timed_out) = match limit {
        None => (child.wait()?, false),
        Some(limit) => {
            let deadline = Instant::now() + limit;
            loop {
                if let Some(status) = child.try_wait()? {
                    break (status, false);
                }
                if Instant::now() >= deadline {
                    kill_process_group(child.id());
                    break (child.wait()?, true);
                }
                thread::sleep(POLL_INTERVAL);
            }
        }
    };
    kill_process_group(child.id());
    if let Some(account) = reap {
        kill_all_processes_of(&[account])?;
    }

    let deadline = Instant::now() + OUTPUT_GRACE;
    let output = ScriptOutput::new(
        status.code().unwrap_or(-1),
        collect(stdout, deadline),
        collect(stderr, deadline),
    );
    Ok((output, timed_out))
}

/// The beginning and the end of a stream, each at most half of
/// [`OUTPUT_LIMIT`].
#[derive(Default)]
struct Kept {
    beginning: Vec<u8>,
    end: VecDeque<u8>,
    left_out: usize,
}

impl Kept {
    fn push(&mut self, data: &[u8]) {
        let half = OUTPUT_LIMIT / 2;
        let room = half - self.beginning.len();
        let (beginning, rest) = data.split_at(room.min(data.len()));
        self.beginning.extend_from_slice(beginning);
        self.end.extend(rest);
        let excess = self.end.len().saturating_sub(half);
        self.end.drain(..excess);
        self.left_out += excess;
    }

    fn text(&mut self) -> String {
        let mut text = String::from_utf8_lossy(&self.beginning).into_owned();
        if self.left_out > 0 {
            text += &format!("\n\n[... {} bytes left out ...]\n\n", self.left_out);
        }
        text + &String::from_utf8_lossy(self.end.make_contiguous())
    }
}

/// A pipe that a thread reads until nobody holds its other end, or until this
/// is dropped.
struct Stream {
    kept: Arc<Mutex<Kept>>,
    ended: mpsc::Receiver<()>,
}

/// Splits a stream into lines for a [`LineReader`].
struct Lines {
    reader: LineReader,
    line: Vec<u8>,
}

impl Lines {
    fn push(&mut self, mut data: &[u8]) {
        while let Some(end) = data.iter().position(|&byte| byte == b'\n') {
            self.extend(&data[..end]);
            self.finish();
            data = &data[end + 1..];
        }
        self.extend(data);
    }

    fn extend(&mut self, data: &[u8]) {
        let room = LINE_LIMIT - self.line.len();
        self.line.extend_from_slice(&data[..room.min(data.len())]);
    }

    fn finish(&mut self) {
        (self.reader)(&String::from_utf8_lossy(&self.line));
        self.line.clear();
    }
}

fn drain<R: Read + Send + 'static>(mut pipe: R, reader: Option<LineReader>) -> Stream {
    let kept = Arc::new(Mutex::new(Kept::default()));
    let (tx, ended) = mpsc::channel();
    let shared = Arc::downgrade(&kept);
    let mut lines = reader.map(|reader| Lines {
        reader,
        line: Vec::new(),
    });
    thread::spawn(move || {
        let mut buf = [0u8; 64 * 1024];
        while let Ok(n @ 1..) = pipe.read(&mut buf) {
            let Some(kept) = shared.upgrade() else {
                return;
            };
            kept.lock().unwrap().push(&buf[..n]);
            drop(kept);
            if let Some(lines) = &mut lines {
                lines.push(&buf[..n]);
            }
        }
        if let Some(lines) = &mut lines {
            lines.finish();
        }
        let _ = tx.send(());
    });
    Stream { kept, ended }
}

fn collect(stream: Option<Stream>, deadline: Instant) -> String {
    let Some(stream) = stream else {
        return String::new();
    };
    let _ = stream
        .ended
        .recv_timeout(deadline.saturating_duration_since(Instant::now()));
    let mut kept = stream.kept.lock().unwrap();
    kept.text()
}

fn kill_process_group(pgid: u32) {
    if let Ok(pgid) = i32::try_from(pgid) {
        // SAFETY: kill has no memory-safety preconditions; a group that is
        // already gone returns ESRCH, which is fine.
        unsafe {
            libc::kill(-pgid, libc::SIGKILL);
        }
    }
}

/// Kill every process that runs as one of `accounts` and wait until none is
/// left.
///
/// Users go together, because each can run a set-user-ID file of another's,
/// and so leave a process of the one just killed. A round counts
/// only if its [`kill_as`] finished and the process table then holds none of
/// them; what the table still holds is killed directly.
pub fn kill_all_processes_of(accounts: &[&Account]) -> io::Result<()> {
    for account in accounts {
        if account.is_privileged_or_self() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                format!("refusing to kill every process of uid {}", account.uid),
            ));
        }
    }
    let uids: Vec<_> = accounts.iter().map(|account| account.uid).collect();
    let deadline = Instant::now() + KILL_LIMIT;
    let mut pause = Duration::from_millis(10);
    loop {
        let signalled = kill_as(&uids);
        let mut left = BTreeSet::new();
        for &uid in &uids {
            left.extend(processes_of(uid)?);
        }
        let problem = match signalled {
            Ok(()) if left.is_empty() => return Ok(()),
            Ok(()) => format!("{left:?} are left"),
            Err(e) => format!("the kill helper failed: {e}"),
        };
        for pid in left {
            // SAFETY: see kill_process_group.
            unsafe {
                libc::kill(pid, libc::SIGKILL);
            }
        }
        if Instant::now() >= deadline {
            return Err(io::Error::other(format!(
                "could not stop the processes of uids {uids:?}: {problem}"
            )));
        }
        thread::sleep(pause);
        pause = (pause + Duration::from_millis(10)).min(Duration::from_millis(250));
    }
}

/// Signal every process of `uids` with `kill(-1, SIGKILL)`, which
/// reaches all of a user's processes in one step, so none can fork its way
/// out.
///
/// The helper that calls it must not be stopped or killed by those it is
/// about to kill. A signal is permitted by the sender's real or effective uid
/// and refused by the target's real and saved uid, so it takes only the
/// effective uid of each user, and [`HELPER_UID`] for the others. It keeps
/// `CAP_SETUID` to change between them, several times, faster than a process
/// can change from one to the other by running a file.
fn kill_as(uids: &[libc::uid_t]) -> io::Result<()> {
    let Some(&first) = uids.first() else {
        return Ok(());
    };
    let uids = uids.to_vec();
    const KEEP: libc::uid_t = libc::uid_t::MAX;
    let mut helper = Command::new("true");
    helper
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    // SAFETY: the closure runs in the forked child, makes only system calls,
    // which are async-signal-safe, and never returns successfully. It signals
    // nothing unless it has given up root and CAP_KILL, with which kill(-1)
    // would reach every process. On Linux, kill(-1) does not signal the
    // caller itself.
    unsafe {
        helper.pre_exec(move || {
            let check = |result: libc::c_int| match result {
                0 => Ok(()),
                _ => Err(io::Error::last_os_error()),
            };
            check(libc::prctl(libc::PR_SET_KEEPCAPS, 1, 0, 0, 0))?;
            check(libc::setgroups(0, std::ptr::null()))?;
            check(libc::setresgid(HELPER_UID, HELPER_UID, HELPER_UID))?;
            check(libc::setresuid(HELPER_UID, first, HELPER_UID))?;
            check(keep_only_cap_setuid())?;
            for _ in 0..KILL_PASSES {
                for &uid in &uids {
                    check(libc::setresuid(KEEP, uid, KEEP))?;
                    libc::kill(-1, libc::SIGKILL);
                }
            }
            libc::_exit(0)
        });
    }
    let status = helper.status()?;
    if status.success() {
        Ok(())
    } else {
        Err(io::Error::other(status.to_string()))
    }
}

/// Drop every capability of the calling thread but `CAP_SETUID`.
fn keep_only_cap_setuid() -> libc::c_int {
    #[repr(C)]
    struct Header {
        version: u32,
        pid: libc::c_int,
    }
    #[repr(C)]
    #[derive(Clone, Copy)]
    struct Data {
        effective: u32,
        permitted: u32,
        inheritable: u32,
    }
    const VERSION_3: u32 = 0x2008_0522;
    const CAP_SETUID: u32 = 1 << 7;
    let header = Header {
        version: VERSION_3,
        pid: 0,
    };
    let none = Data {
        effective: 0,
        permitted: 0,
        inheritable: 0,
    };
    let low = Data {
        effective: CAP_SETUID,
        permitted: CAP_SETUID,
        inheritable: 0,
    };
    let data = [low, none];
    // SAFETY: version 3 takes a header and two data structs of this layout.
    unsafe { libc::syscall(libc::SYS_capset, &header, data.as_ptr()) as libc::c_int }
}

/// Live processes whose real, effective or saved uid is `uid`.
pub fn processes_of(uid: u32) -> io::Result<Vec<i32>> {
    let own = std::process::id() as i32;
    let mut pids = Vec::new();
    for entry in std::fs::read_dir("/proc")? {
        let entry = entry?;
        let Some(pid) = entry
            .file_name()
            .to_str()
            .and_then(|s| s.parse::<i32>().ok())
        else {
            continue;
        };
        if pid == own {
            continue;
        }
        let status = match std::fs::read(entry.path().join("status")) {
            Ok(status) => status,
            // It exited between the listing and the read.
            Err(e)
                if e.kind() == io::ErrorKind::NotFound || e.raw_os_error() == Some(libc::ESRCH) =>
            {
                continue;
            }
            Err(e) => return Err(e),
        };
        // A process chooses its name, which need not be UTF-8.
        let status = String::from_utf8_lossy(&status);
        if status_matches(&status, uid) {
            pids.push(pid);
        }
    }
    Ok(pids)
}

/// Whether a `/proc/<pid>/status` belongs to a live process of `uid`. Zombies
/// no longer run and cannot be killed, so they do not count. A process whose
/// main thread has exited looks like one too, but has other threads left.
fn status_matches(status: &str, uid: u32) -> bool {
    let mut uids = None;
    let mut dead = false;
    let mut threads = 0;
    for line in status.lines() {
        if let Some(state) = line.strip_prefix("State:") {
            dead = matches!(state.trim_start().chars().next(), Some('Z' | 'X'));
        } else if let Some(count) = line.strip_prefix("Threads:") {
            threads = count.trim().parse().unwrap_or(0);
        } else if let Some(rest) = line.strip_prefix("Uid:") {
            uids = Some(
                rest.split_whitespace()
                    .take(3)
                    .filter_map(|u| u.parse::<u32>().ok())
                    .collect::<Vec<_>>(),
            );
        }
    }
    (!dead || threads > 1) && uids.is_some_and(|u| u.contains(&uid))
}

#[cfg(test)]
mod tests {
    use std::ffi::OsStr;
    use std::os::unix::ffi::OsStrExt;
    use std::os::unix::fs::PermissionsExt;

    use super::*;
    use crate::isolation::account::effective_uid;
    use std::path::PathBuf;

    fn sh(script: &str) -> Command {
        let mut cmd = Command::new("sh");
        cmd.arg("-c").arg(script);
        cmd
    }

    #[test]
    fn captures_status_and_both_streams() {
        let out = run_captured(sh("echo out; echo err >&2; exit 3"), None).unwrap();
        assert_eq!(out.code, 3);
        assert_eq!(out.stdout, "out\n");
        assert_eq!(out.stderr, "err\n");
    }

    #[test]
    fn a_long_stream_keeps_its_beginning_and_its_end() {
        let size = 3 * OUTPUT_LIMIT;
        let print = format!("echo first; head -c {size} /dev/zero; echo last");
        let out = run_captured(sh(&format!("({print}); ({print}) >&2; exit 3")), None).unwrap();
        assert_eq!(out.code, 3);
        for stream in [out.stdout, out.stderr] {
            let left_out = size + "first\nlast\n".len() - OUTPUT_LIMIT;
            let marker = format!("\n\n[... {left_out} bytes left out ...]\n\n");
            assert!(stream.starts_with("first\n") && stream.ends_with("last\n"));
            assert_eq!(stream.find(&marker), Some(OUTPUT_LIMIT / 2));
            assert_eq!(stream.len(), OUTPUT_LIMIT + marker.len());
        }
    }

    #[test]
    fn a_stream_at_the_limit_is_kept_whole() {
        let out = run_captured(sh(&format!("head -c {OUTPUT_LIMIT} /dev/zero")), None).unwrap();
        assert!(out.stdout.len() == OUTPUT_LIMIT && out.stdout.bytes().all(|b| b == 0));
    }

    #[test]
    fn a_reader_gets_every_line_also_those_that_are_not_kept() {
        let read = [(); 2].map(|_| Arc::new(Mutex::new(Vec::new())));
        let readers = read.clone().map(|lines| -> LineReader {
            Box::new(move |line| lines.lock().unwrap().push(line.to_string()))
        });
        let long = 2 * OUTPUT_LIMIT;
        let script = format!(
            "echo one; echo; head -c {long} /dev/zero; echo; echo two >&2; yes | head -c {long}; printf end"
        );
        let (out, _) = run_captured_reading(sh(&script), None, None, Some(readers)).unwrap();
        assert!(out.stdout.contains("bytes left out"));
        let [stdout, stderr] = read.map(|lines| std::mem::take(&mut *lines.lock().unwrap()));
        assert_eq!(stdout[..2], ["one", ""]);
        assert_eq!(stdout[2].len(), LINE_LIMIT);
        assert_eq!(stdout.len(), 3 + long / 2 + 1);
        assert_eq!(stdout.last().unwrap(), "end");
        assert_eq!(stderr, ["two", ""]);
    }

    #[test]
    fn stdin_is_closed() {
        let mut cmd = sh("readlink /proc/$$/fd/0");
        // A test's own stdin can be /dev/null, which a child would inherit.
        cmd.stdin(Stdio::piped());
        let out = run_captured(cmd, None).unwrap();
        assert_eq!(out.stdout, "/dev/null\n");
    }

    #[test]
    fn background_processes_in_the_group_are_killed() {
        let out = run_captured(sh("sleep 60 & echo $!"), None).unwrap();
        let stat = format!("/proc/{}/stat", out.stdout.trim());
        let deadline = Instant::now() + Duration::from_secs(10);
        // A zombie has exited; init has not collected it yet.
        while std::fs::read_to_string(&stat).is_ok_and(|s| !s.contains(") Z ")) {
            assert!(Instant::now() < deadline, "the background sleep survived");
            thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn refuses_to_reap_root_or_itself() {
        for uid in [0, effective_uid()] {
            let account = Account {
                name: "x".into(),
                uid,
                gid: uid,
                home: PathBuf::new(),
            };
            assert!(kill_all_processes_of(&[&account]).is_err());
        }
    }

    #[test]
    fn status_parsing_matches_any_of_real_effective_and_saved_uid() {
        let status = |state: &str, uids: &str| {
            format!("Name:\tbash\nState:\t{state}\nPid:\t42\nUid:\t{uids}\nGid:\t0\t0\t0\t0\n")
        };
        assert!(status_matches(
            &status("S (sleeping)", "999\t999\t999\t999"),
            999
        ));
        assert!(status_matches(&status("R (running)", "999\t0\t0\t0"), 999));
        assert!(status_matches(&status("S (sleeping)", "0\t0\t999\t0"), 999));
        assert!(!status_matches(
            &status("S (sleeping)", "0\t0\t0\t999"),
            999
        ));
        assert!(!status_matches(
            &status("Z (zombie)", "999\t999\t999\t999"),
            999
        ));
        assert!(!status_matches(
            &status("S (sleeping)", "1000\t1000\t1000\t1000"),
            999
        ));
        assert!(!status_matches("Name:\tx\n", 999));
        let zombie = status("Z (zombie)", "999\t999\t999\t999");
        assert!(!status_matches(&format!("{zombie}Threads:\t1\n"), 999));
        assert!(status_matches(&format!("{zombie}Threads:\t2\n"), 999));
    }

    #[test]
    fn lists_its_own_children() {
        let mut child = Command::new("sleep").arg("30").spawn().unwrap();
        let pids = processes_of(effective_uid()).unwrap();
        assert!(pids.contains(&(child.id() as i32)));
        assert!(!pids.contains(&(std::process::id() as i32)));
        child.kill().unwrap();
        child.wait().unwrap();
    }

    #[test]
    fn lists_a_process_whose_name_is_not_utf8() {
        let tmp = tempfile::tempdir().unwrap();
        // A process is named after the file it runs.
        let program = tmp.path().join(OsStr::from_bytes(b"\xff\xfe"));
        std::fs::write(&program, "#!/bin/sh\nread -r _\n").unwrap();
        std::fs::set_permissions(&program, std::fs::Permissions::from_mode(0o755)).unwrap();
        let mut child = Command::new(&program)
            .stdin(Stdio::piped())
            .spawn()
            .unwrap();
        let pids = processes_of(effective_uid()).unwrap();
        assert!(pids.contains(&(child.id() as i32)));
        drop(child.stdin.take());
        child.wait().unwrap();
    }
}
