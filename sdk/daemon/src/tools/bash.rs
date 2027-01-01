use std::fmt::Write as _;
use std::fs::File;
use std::io::{Read, Write};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::{Arc, Mutex, mpsc};
use std::thread;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, anyhow};
use serde::Deserialize;

use crate::isolation::{TrackedGroup, agent_account};

use super::Tool;
use super::response::{ScriptResult, ToolResult};
use super::{ToolRequest, ToolResponse, parse_and_run};

/// Tool-specific result alias
pub type BashResult = ScriptResult;

/// How long one command may run before the shell is killed and replaced.
const COMMAND_TIMEOUT: Duration = Duration::from_secs(600);

/// How long the shell may take to read its startup files.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(60);

/// How long to keep reading output once the shell has exited, when a process
/// it left behind holds a pipe open.
const EXIT_GRACE: Duration = Duration::from_secs(1);

/// The code of a command that ran out of time, as with `timeout(1)`.
const TIMED_OUT: i32 = 124;

/// Interactive bash shell tool.
#[derive(Debug)]
pub struct Bash {
    working_dir: PathBuf,
    timeout: Duration,
    shell: Option<Shell>,
}

#[derive(Debug, Deserialize)]
struct Argument {
    command: String,
}

impl Tool for Bash {
    fn name(&self) -> String {
        "bash".into()
    }

    fn description(&self) -> String {
        "A bash session started at the source folder".into()
    }

    fn handle(&mut self, request: ToolRequest) -> ToolResponse {
        parse_and_run::<Argument, _>(&request, |argument| {
            self.execute(&argument.command)
                .map(ToolResult::Script)
                .map_err(|e| anyhow!("{}", e))
        })
    }
}

impl Bash {
    pub fn new<P: AsRef<Path>>(working_directory: P) -> Result<Self> {
        Self::with_timeout(working_directory, COMMAND_TIMEOUT)
    }

    fn with_timeout<P: AsRef<Path>>(working_directory: P, timeout: Duration) -> Result<Self> {
        let working_dir = working_directory.as_ref().to_path_buf();
        let shell = Shell::spawn(&working_dir)?;
        Ok(Self {
            working_dir,
            timeout,
            shell: Some(shell),
        })
    }

    /// Run `command` in the shell and wait for it to finish.
    ///
    /// Commands run in the current shell context, so `cd` and `export` carry
    /// over. A command that exits the shell, or runs longer than the timeout,
    /// ends it, and the next command starts in a fresh shell. The shell runs as
    /// the agent's unprivileged user, so command injection gains nothing.
    fn execute(&mut self, command: &str) -> Result<BashResult> {
        let mut shell = match self.shell.take() {
            Some(shell) => shell,
            None => Shell::spawn(&self.working_dir)?,
        };
        let (end, stdout, mut stderr) = shell.exchange(command, Instant::now() + self.timeout);
        let code = match end {
            End::Done(code) => {
                self.shell = Some(shell);
                code
            }
            End::Exited(code) => code,
            End::TimedOut => {
                let _ = write!(
                    stderr,
                    "\nssebench: the command did not finish within {}s; the shell was \
                     killed, and the next command starts in a fresh one\n",
                    self.timeout.as_secs()
                );
                TIMED_OUT
            }
        };
        Ok(BashResult::new(code, stdout, stderr))
    }
}

/// What the shell's reader and waiter threads report.
enum Event {
    Stdout(Vec<u8>),
    Stderr(Vec<u8>),
    /// A pipe reached its end.
    Closed,
    Exited(i32),
}

/// How a command ended.
enum End {
    /// It finished with this code; the shell is ready for the next one.
    Done(i32),
    /// The shell exited with this code.
    Exited(i32),
    TimedOut,
}

/// One `bash -i` process and the output no command has claimed yet.
#[derive(Debug)]
struct Shell {
    /// Lines for the writer thread: a stopped shell blocks the write, and the
    /// deadline must still hold.
    input: mpsc::Sender<Vec<u8>>,
    // Mutex only to make the tool Sync; the tool lock already serialises calls.
    events: Mutex<mpsc::Receiver<Event>>,
    pgid: i32,
    /// Whether the shell has been reaped, after which its pid, and so the
    /// group id, may belong to another process. Held while reaping.
    reaped: Arc<Mutex<bool>>,
    stdout: Stream,
    stderr: Stream,
}

impl Shell {
    fn spawn(working_dir: &Path) -> Result<Self> {
        // Without line editing, bash -i reads its input as it comes: readline
        // would echo it to stderr and act on control characters.
        let mut child = agent_account()
            .command("bash")
            .current_dir(working_dir)
            .args(["--noediting", "-i"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0)
            .spawn()?;
        let pgid = i32::try_from(child.id()).context("pid out of range")?;
        let group = TrackedGroup::new(child.id());
        let mut stdin = child.stdin.take().context("failed to capture stdin")?;
        let stdout = child.stdout.take().context("failed to capture stdout")?;
        let stderr = child.stderr.take().context("failed to capture stderr")?;

        let (input, lines) = mpsc::channel::<Vec<u8>>();
        thread::spawn(move || {
            for line in lines {
                if stdin.write_all(&line).and_then(|()| stdin.flush()).is_err() {
                    break;
                }
            }
        });

        let (tx, rx) = mpsc::channel();
        forward(stdout, tx.clone(), Event::Stdout);
        forward(stderr, tx.clone(), Event::Stderr);
        let reaped = Arc::new(Mutex::new(false));
        let waiter_reaped = Arc::clone(&reaped);
        thread::spawn(move || {
            wait_for_exit(pgid);
            let mut reaped = waiter_reaped.lock().unwrap_or_else(|e| e.into_inner());
            // What the shell left running ends with it.
            kill_group(pgid);
            let code = child.wait().ok().and_then(|s| s.code()).unwrap_or(-1);
            *reaped = true;
            drop(reaped);
            drop(group);
            let _ = tx.send(Event::Exited(code));
        });

        let mut shell = Self {
            input,
            events: Mutex::new(rx),
            pgid,
            reaped,
            stdout: Stream::default(),
            stderr: Stream::default(),
        };
        // A first, empty command swallows what the startup files and the first
        // prompt print, and clears the prompts for every later command.
        match shell.exchange(":", Instant::now() + STARTUP_TIMEOUT).0 {
            End::Done(_) => Ok(shell),
            End::Exited(code) => Err(anyhow!("bash exited at startup with code {code}")),
            End::TimedOut => Err(anyhow!("bash did not start within {STARTUP_TIMEOUT:?}")),
        }
    }

    /// Send `command` and collect its output until both end markers arrive.
    ///
    /// The command goes through `eval` as one ANSI-C quoted word, so the input
    /// line is plain ASCII: history expansion, a trailing comment or `&`, or an
    /// unterminated quote cannot swallow the markers. Each call has its own
    /// marker, so output that a timed-out command prints later cannot end
    /// another, and the marker is searched for anywhere in the stream, so the
    /// output need not end with a newline. The prompts are cleared after the
    /// command, so the next prompt adds nothing to the next command's stderr.
    fn exchange(&mut self, command: &str, deadline: Instant) -> (End, String, String) {
        let nonce = nonce();
        let (head, tail) = ("___SSE_EXIT_", format!("{nonce}___"));
        let marker = format!("{head}{tail}");
        let line = format!(
            "builtin eval {} </dev/null; __sse_status=$?; PS0= PS1= PS2= PROMPT_COMMAND=; \
             builtin printf '%s%s%d\\n' {head} {tail} \"$__sse_status\"; \
             builtin printf '%s%s\\n' {head} {tail} >&2\n",
            ansi_c_quote(command)
        );
        // A shell that died cannot take the line; its exit arrives as an event.
        let _ = self.input.send(line.into_bytes());

        let events = self.events.lock().unwrap();
        let mut deadline = deadline;
        let mut code = None;
        let mut stdout = None;
        let mut stderr = None;
        let mut exited = None;
        let mut open_pipes = 2;
        loop {
            if stdout.is_none() {
                if let Some((before, rest)) = self.stdout.take_through(marker.as_bytes()) {
                    code = String::from_utf8_lossy(&rest).trim().parse::<i32>().ok();
                    stdout = Some(before);
                }
            }
            if stderr.is_none() {
                if let Some((before, _)) = self.stderr.take_through(marker.as_bytes()) {
                    stderr = Some(before);
                }
            }
            if let (Some(out), Some(err)) = (&stdout, &stderr) {
                return (End::Done(code.unwrap_or(-1)), lossy(out), lossy(err));
            }
            // Checked here too: output that keeps arriving would never let
            // recv_timeout time out.
            if Instant::now() >= deadline {
                break;
            }

            let wait = deadline.saturating_duration_since(Instant::now());
            match events.recv_timeout(wait) {
                Ok(Event::Stdout(data)) => self.stdout.data.extend_from_slice(&data),
                Ok(Event::Stderr(data)) => self.stderr.data.extend_from_slice(&data),
                Ok(Event::Closed) => open_pipes -= 1,
                Ok(Event::Exited(status)) => {
                    exited = Some(status);
                    deadline = deadline.min(Instant::now() + EXIT_GRACE);
                }
                Err(_) => break,
            }
            if exited.is_some() && open_pipes == 0 {
                break;
            }
        }

        let end = exited.map_or(End::TimedOut, End::Exited);
        let out = stdout.unwrap_or_else(|| self.stdout.take_all());
        let err = stderr.unwrap_or_else(|| self.stderr.take_all());
        (end, lossy(&out), lossy(&err))
    }
}

impl Drop for Shell {
    /// Kill the shell and what it started, which matters when a command timed
    /// out: background jobs stay in the shell's process group, since an
    /// interactive shell without a terminal has no job control.
    fn drop(&mut self) {
        let reaped = self.reaped.lock().unwrap_or_else(|e| e.into_inner());
        if !*reaped {
            kill_group(self.pgid);
        }
    }
}

fn kill_group(pgid: i32) {
    // SAFETY: kill has no memory-safety preconditions; a group that is already
    // gone returns ESRCH.
    unsafe {
        libc::kill(-pgid, libc::SIGKILL);
    }
}

/// Wait until process `pid` has exited, without reaping it: until it is
/// reaped, its pid and group id cannot be reused.
fn wait_for_exit(pid: i32) {
    loop {
        // SAFETY: waitid only writes to `info`, a siginfo_t we own, for which
        // all zeroes is a valid value.
        let rc = unsafe {
            let mut info: libc::siginfo_t = std::mem::zeroed();
            libc::waitid(
                libc::P_PID,
                pid as libc::id_t,
                &mut info,
                libc::WEXITED | libc::WNOWAIT,
            )
        };
        if rc == 0 || std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted {
            return;
        }
    }
}

/// Bytes read from one pipe that no command has claimed yet.
#[derive(Debug, Default)]
struct Stream {
    data: Vec<u8>,
    /// Where the marker search resumes; no earlier byte can start a marker.
    scanned: usize,
}

impl Stream {
    /// Take the bytes before `marker` and the rest of the marker's line, once
    /// that line is complete. What follows stays for the next command.
    fn take_through(&mut self, marker: &[u8]) -> Option<(Vec<u8>, Vec<u8>)> {
        let from = self.scanned.saturating_sub(marker.len() - 1);
        let Some(at) = find(&self.data[from..], marker).map(|i| from + i) else {
            self.scanned = self.data.len();
            return None;
        };
        self.scanned = at;
        let rest = at + marker.len();
        let end = rest + find(&self.data[rest..], b"\n")?;
        let after = self.data.split_off(end + 1);
        let line = self.data[rest..end].to_vec();
        self.data.truncate(at);
        self.scanned = 0;
        Some((std::mem::replace(&mut self.data, after), line))
    }

    fn take_all(&mut self) -> Vec<u8> {
        self.scanned = 0;
        std::mem::take(&mut self.data)
    }
}

fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

/// Output is returned as JSON strings, so bytes that are not UTF-8 become
/// U+FFFD. The whole output is decoded at once, so a character split across
/// reads stays whole.
fn lossy(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).into_owned()
}

/// Read a pipe on a thread and forward each chunk as it arrives.
fn forward<R, F>(mut pipe: R, tx: mpsc::Sender<Event>, wrap: F)
where
    R: Read + Send + 'static,
    F: Fn(Vec<u8>) -> Event + Send + 'static,
{
    thread::spawn(move || {
        let mut buf = [0u8; 64 * 1024];
        while let Ok(n @ 1..) = pipe.read(&mut buf) {
            if tx.send(wrap(buf[..n].to_vec())).is_err() {
                return;
            }
        }
        let _ = tx.send(Event::Closed);
    });
}

/// `command` as one bash `$'...'` word, every byte but letters and digits
/// escaped.
fn ansi_c_quote(command: &str) -> String {
    let mut quoted = String::with_capacity(command.len() * 2 + 3);
    quoted.push_str("$'");
    for byte in command.bytes() {
        if byte.is_ascii_alphanumeric() {
            quoted.push(byte as char);
        } else {
            let _ = write!(quoted, "\\x{byte:02x}");
        }
    }
    quoted.push('\'');
    quoted
}

/// A random marker suffix, so that a command cannot print the marker of the
/// call it runs in, nor end a later call with output printed late.
fn nonce() -> String {
    let mut bytes = [0u8; 12];
    if File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .is_err()
    {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos();
        bytes.copy_from_slice(&now.to_le_bytes()[..12]);
    }
    bytes.iter().fold(String::new(), |mut s, b| {
        let _ = write!(s, "{b:02x}");
        s
    })
}

#[cfg(test)]
mod tests {
    use std::thread;
    use std::time::{Duration, Instant};

    use super::*;

    fn bash() -> (tempfile::TempDir, Bash) {
        let dir = tempfile::tempdir().unwrap();
        let bash = Bash::with_timeout(dir.path(), Duration::from_secs(3)).unwrap();
        (dir, bash)
    }

    /// Run `command`, failing instead of hanging when it does not answer.
    fn run(bash: &mut Bash, command: &str) -> BashResult {
        let started = Instant::now();
        let result = bash.execute(command).unwrap();
        assert!(
            started.elapsed() < Duration::from_secs(2) || result.code == TIMED_OUT,
            "{command:?} took {:?}",
            started.elapsed()
        );
        result
    }

    /// The state letter in `/proc/<pid>/stat`, `None` once the process is gone.
    fn process_state(pid: i32) -> Option<char> {
        let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        stat.rsplit_once(") ")?.1.chars().next()
    }

    fn wait_until(failure: &str, done: impl Fn() -> bool) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while !done() {
            assert!(Instant::now() < deadline, "{failure}");
            thread::sleep(Duration::from_millis(10));
        }
    }

    fn ok(stdout: &str) -> BashResult {
        BashResult::new(0, stdout.into(), String::new())
    }

    #[test]
    fn output_without_a_final_newline_is_returned_exactly() {
        let (_dir, mut bash) = bash();
        assert_eq!(run(&mut bash, "printf x"), ok("x"));
        assert_eq!(run(&mut bash, "echo next"), ok("next\n"));
        assert_eq!(run(&mut bash, "printf ''"), ok(""));
    }

    #[test]
    fn stderr_is_returned_exactly_and_kept_apart() {
        let (_dir, mut bash) = bash();
        let result = run(&mut bash, "printf err >&2");
        assert_eq!(result, BashResult::new(0, String::new(), "err".into()));
        let result = run(&mut bash, "echo one >&2; echo out; echo two >&2; (exit 3)");
        assert_eq!(
            result,
            BashResult::new(3, "out\n".into(), "one\ntwo\n".into())
        );
    }

    #[test]
    fn carriage_returns_are_kept() {
        let (_dir, mut bash) = bash();
        assert_eq!(run(&mut bash, r"printf 'a\r'"), ok("a\r"));
        assert_eq!(run(&mut bash, r"printf 'b\r\n'"), ok("b\r\n"));
    }

    #[test]
    fn non_utf8_output_is_replaced_and_split_characters_stay_whole() {
        let (_dir, mut bash) = bash();
        assert_eq!(
            run(&mut bash, r"printf 'a\xffb\xe2\x82'"),
            ok("a\u{fffd}b\u{fffd}")
        );
        assert_eq!(
            run(&mut bash, r"printf '\xe2'; sleep 0.2; printf '\x82\xac'"),
            ok("€")
        );
        assert_eq!(run(&mut bash, "echo after"), ok("after\n"));
    }

    #[test]
    fn large_output_without_a_newline_is_returned_whole() {
        let (_dir, mut bash) = bash();
        let result = run(&mut bash, "head -c 3000000 /dev/zero | tr '\\0' a");
        assert_eq!(result.code, 0);
        assert_eq!(result.stdout.len(), 3_000_000);
        assert!(result.stdout.bytes().all(|b| b == b'a'));
        assert_eq!(run(&mut bash, "echo after"), ok("after\n"));
    }

    #[test]
    fn the_shell_keeps_its_state() {
        let (dir, mut bash) = bash();
        run(
            &mut bash,
            "mkdir sub && cd sub && export BASH_TOOL_TEST=kept",
        );
        let cwd = dir.path().join("sub").canonicalize().unwrap();
        assert_eq!(
            run(&mut bash, "pwd -P; echo $BASH_TOOL_TEST"),
            ok(&format!("{}\nkept\n", cwd.display()))
        );
    }

    #[test]
    fn awkward_commands_still_answer() {
        let (_dir, mut bash) = bash();
        assert_eq!(run(&mut bash, "echo hi! # a comment"), ok("hi!\n"));
        assert_eq!(run(&mut bash, "echo 'it''s'\t\"$((1+1))\""), ok("its 2\n"));
        assert_eq!(run(&mut bash, "cat <<'EOF'\nline\nEOF"), ok("line\n"));
        assert_eq!(run(&mut bash, "sleep 0 &").code, 0);
        assert_eq!(run(&mut bash, "cat"), ok(""));
        let result = run(&mut bash, "echo \"unterminated");
        assert_ne!(result.code, 0);
        assert!(result.stderr.contains("unexpected EOF"), "{result:?}");
        assert_eq!(run(&mut bash, "echo after"), ok("after\n"));
    }

    #[test]
    fn a_timed_out_command_leaves_a_working_shell() {
        let (_dir, mut bash) = bash();
        run(&mut bash, "export BASH_TOOL_TEST=lost");
        let started = Instant::now();
        let result = run(&mut bash, "printf partial; sleep 30");
        assert!(started.elapsed() < Duration::from_secs(5));
        assert_eq!(result.code, TIMED_OUT);
        assert_eq!(result.stdout, "partial");
        assert!(result.stderr.contains("did not finish"), "{result:?}");
        assert_eq!(
            run(&mut bash, "echo \"next${BASH_TOOL_TEST}\""),
            ok("next\n")
        );
    }

    #[test]
    fn a_stopped_shell_cannot_block_the_next_call_past_its_deadline() {
        let (_dir, mut bash) = bash();
        run(&mut bash, "(sleep 0.2; kill -STOP $$) &");
        let shell = bash.shell.as_ref().unwrap().pgid;
        wait_until("the shell did not stop", || {
            process_state(shell) == Some('T')
        });
        // Larger than a pipe holds, so the line cannot be written.
        let long = format!(": {}", "a".repeat(1 << 20));
        // On a thread of its own: a write that blocks would hang the test.
        let (done, answer) = std::sync::mpsc::channel();
        thread::spawn(move || {
            let code = run(&mut bash, &long).code;
            let _ = done.send((code, bash));
        });
        let (code, mut bash) = answer
            .recv_timeout(Duration::from_secs(20))
            .expect("the call outlived its deadline");
        assert_eq!(code, TIMED_OUT);
        assert_eq!(run(&mut bash, "echo after"), ok("after\n"));
    }

    #[test]
    fn exit_ends_the_shell_and_the_next_command_gets_a_new_one() {
        let (_dir, mut bash) = bash();
        let result = run(&mut bash, "echo bye; exit 7");
        // An interactive bash says "exit" as it leaves.
        assert_eq!(result, BashResult::new(7, "bye\n".into(), "exit\n".into()));
        assert_eq!(run(&mut bash, "echo again"), ok("again\n"));
    }

    #[test]
    fn background_jobs_end_with_the_shell() {
        let (_dir, mut bash) = bash();
        let pid = run(&mut bash, "sleep 30 & echo $!; exit 0").stdout;
        let pid = pid.trim().parse().unwrap();
        wait_until("the background job survived", || {
            matches!(process_state(pid), None | Some('Z'))
        });
    }

    #[test]
    fn markers_are_found_across_reads() {
        let mut stream = Stream::default();
        stream.data.extend_from_slice(b"outMAR");
        assert!(stream.take_through(b"MARKER").is_none());
        stream.data.extend_from_slice(b"KER0");
        assert!(stream.take_through(b"MARKER").is_none());
        stream.data.extend_from_slice(b"\nnext");
        assert_eq!(
            stream.take_through(b"MARKER"),
            Some((b"out".to_vec(), b"0".to_vec()))
        );
        assert_eq!(stream.take_all(), b"next");
    }
}
