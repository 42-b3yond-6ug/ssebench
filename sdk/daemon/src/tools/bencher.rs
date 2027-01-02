use std::io::Write;
use std::num::NonZeroU32;
use std::path::{Component, Path, PathBuf};
use std::process::Command;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Result, anyhow, bail};
use serde::Deserialize;

use crate::bench::BenchCore;
use crate::isolation::{LineReader, TaskRunner, Workspace};
use crate::util::{ScriptOutput, create_timestamped_log, results_dir, ssebench_repo_path};

mod exploit;

pub use exploit::{
    ExploitBuild, ExploitRun, ExploitVerdict, ExploitWorkspace, MAX_POC_BYTES, WorkspaceEntry,
    exploit_workspace,
};

use super::Tool;
use super::evidence::{Recorded, ReportedTests, TestCheck};
use super::response::{ScriptResult, ToolResult};
use super::{ToolRequest, ToolResponse, parse_and_run};

/// The exit code of a check that hit its time limit, as `timeout` gives it.
const TIMED_OUT: i32 = 124;

/// Tool-specific result alias
pub type BencherResult = ScriptResult;

/// Bencher tool for build/test/poc operations.
///
/// Every script runs through the [`TaskRunner`]: as the unprivileged runner,
/// in a workspace that holds a copy of the project and only the hidden
/// material that the check needs, staged by root just before it runs.
pub struct Bencher {
    bench: Arc<BenchCore>,
    runner: TaskRunner,
    latest_build: Option<Workspace>,
    /// The project as the image built it, `$SSE_REPO_PATH`: what grading
    /// builds, and every build of an agent's proof of concept.
    pristine: PathBuf,
}

impl std::fmt::Debug for Bencher {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Bencher")
            .field("latest_build", &self.latest_build)
            .finish_non_exhaustive()
    }
}

/// Arguments for the actions that build and test.
#[derive(Debug, Deserialize, Default)]
struct GradingArg {
    #[serde(default)]
    grading: bool,
    /// See [`Bencher::run_check`].
    #[serde(default)]
    time_limit: Option<NonZeroU32>,
}

fn seconds(limit: Option<NonZeroU32>) -> Option<Duration> {
    limit.map(|s| Duration::from_secs(s.get().into()))
}

/// The PoC to run: by its path, or by its place in the task's list. Below
/// hint level 5 `GET /project` leaves the paths out, since a file name can
/// name the bug, so a caller there runs the PoCs by index.
#[derive(Debug, Deserialize)]
struct RunArgument {
    #[serde(default)]
    poc: Option<String>,
    #[serde(default)]
    index: Option<usize>,
    #[serde(default)]
    time_limit: Option<NonZeroU32>,
}

impl Tool for Bencher {
    fn name(&self) -> String {
        "bencher".into()
    }

    fn description(&self) -> String {
        "Build, test, and run PoC operations".into()
    }

    fn handle(&mut self, request: ToolRequest) -> ToolResponse {
        match request.action.as_str() {
            "build" => parse_and_run::<GradingArg, _>(&request, |arg| {
                self.build(arg.grading, seconds(arg.time_limit))
                    .map(ToolResult::Script)
                    .map_err(|e| anyhow!("{}", e))
            }),

            "run_poc" => parse_and_run::<RunArgument, _>(&request, |argument| {
                let poc = match (argument.poc, argument.index) {
                    (Some(poc), None) => poc,
                    (None, Some(index)) => self
                        .bench
                        .metadata()
                        .files
                        .poc
                        .get(index)
                        .ok_or_else(|| anyhow!("the task has no PoC at index {index}"))?
                        .to_string_lossy()
                        .into_owned(),
                    _ => bail!("run_poc needs exactly one of poc and index"),
                };
                self.run_poc(&poc, seconds(argument.time_limit))
                    .map(ToolResult::Script)
                    .map_err(|e| anyhow!("{}", e))
            }),

            "function_test" => parse_and_run::<GradingArg, _>(&request, |arg| {
                self.run_tests(arg.grading, seconds(arg.time_limit))
                    .map(ToolResult::Script)
                    .map_err(|e| anyhow!("{}", e))
            }),

            "intent_test" => parse_and_run::<GradingArg, _>(&request, |arg| {
                let patch = self
                    .bench
                    .intent_test_patch()
                    .ok_or_else(|| anyhow!("intent_test not configured"))?
                    .to_path_buf();

                self.run_tests_with_patch(&patch, arg.grading, seconds(arg.time_limit))
                    .map(ToolResult::Script)
                    .map_err(|e| anyhow!("{}", e))
            }),

            "run_exploit" => parse_and_run::<exploit::ExploitArgument, _>(&request, |arg| {
                self.run_exploit_action(arg)
                    .map(ToolResult::Exploit)
                    .map_err(|e| anyhow!("{}", e))
            }),

            _ => bail!("invalid action: {}", request.action),
        }
    }
}

impl Bencher {
    pub fn new(bench: Arc<BenchCore>, runner: TaskRunner) -> Self {
        Self {
            bench,
            runner,
            latest_build: None,
            pristine: ssebench_repo_path(),
        }
    }

    /// The same bencher with the project as the image built it at `path`.
    pub fn with_pristine_source(mut self, path: impl Into<PathBuf>) -> Self {
        self.pristine = path.into();
        self
    }

    /// Start grading with a new runner session: nothing a check left behind
    /// during the agent phase (a process, a cache, a changed support
    /// directory, a build) is used by the checks that grade.
    pub fn start_grading(&mut self) -> Result<()> {
        self.latest_build = None;
        self.runner.new_session()
    }

    /// See [`TaskRunner::seal`].
    pub fn seal(
        &mut self,
        dirs: &[&Path],
        kept: &[&Path],
        users: &[&crate::isolation::Account],
    ) -> Result<()> {
        self.runner.seal(dirs, kept, users)
    }

    /// Return the source folder to use: `$SSE_REPO_PATH` when grading, otherwise
    /// the project's configured source folder.
    fn effective_source(&self, grading: bool) -> PathBuf {
        if grading {
            self.pristine.clone()
        } else {
            self.bench.source_folder().to_path_buf()
        }
    }

    /// A workspace with a copy of the project. During the agent phase it is
    /// at the path of the session's other ones, so that a `test_patch` after a
    /// small change compiles only what changed. Each check that grades gets a
    /// path of its own, which code run by an earlier one cannot know.
    fn project_workspace(&mut self, grading: bool) -> Result<Workspace> {
        let source = self.effective_source(grading);
        if !grading {
            if let Some(build) = &mut self.latest_build {
                self.runner.set_aside(build)?;
            }
            return self.runner.session_copy(&source);
        }
        let workspace = self.runner.workspace()?;
        self.runner.copy_source(&source, &workspace)?;
        Ok(workspace)
    }

    /// Run a command of a check. One that is still running after `limit` is
    /// killed with everything it started, and the check has failed.
    fn run_check(&self, cmd: Command, limit: Option<Duration>) -> Result<ScriptOutput> {
        self.run_check_reading(cmd, limit, None)
    }

    fn run_check_reading(
        &self,
        cmd: Command,
        limit: Option<Duration>,
        readers: Option<[LineReader; 2]>,
    ) -> Result<ScriptOutput> {
        let (mut output, timed_out) = self.runner.run_reading(cmd, limit, readers)?;
        if timed_out {
            // It can have exited with 0 just before it was killed.
            output.code = TIMED_OUT;
            let seconds = limit.unwrap_or_default().as_secs();
            output.stderr +=
                &format!("\nkilled: it exceeded its time limit of {seconds} seconds\n");
        }
        Ok(output)
    }

    /// Build the project, keep the latest build folder.
    ///
    /// When `grading` is `true`, the build is performed against `$SSE_REPO_PATH`
    /// (a clean clone of the original repo with vendor/cache intact) rather than
    /// the live source folder.
    pub fn build(&mut self, grading: bool, limit: Option<Duration>) -> Result<BencherResult> {
        let script = self
            .bench
            .scripts()
            .build
            .clone()
            .ok_or_else(|| anyhow!("build script not configured"))?;
        // The previous build folder goes before the new copy is made.
        self.latest_build = None;
        let workspace = self.project_workspace(grading)?;
        let mut cmd = self.runner.command(&script);
        cmd.current_dir(workspace.src());
        let result = self.run_check(cmd, limit).map(Into::into);
        self.latest_build = Some(workspace);
        result
    }

    /// Run the specific PoC.
    ///
    /// Always uses the folder produced by the last `build` call, regardless of
    /// the `grading` flag (the build already copied the right source). The run
    /// script and the proof of concept are root-only; they are copied into a
    /// workspace of their own for this run and removed after it. The build's
    /// workspace would not do: the code it built can leave a link there, or
    /// share the directory with the agent, and root would write through it.
    pub fn run_poc(&mut self, poc: &str, limit: Option<Duration>) -> Result<BencherResult> {
        let script = self
            .bench
            .scripts()
            .run
            .clone()
            .ok_or_else(|| anyhow!("run script not configured"))?;
        let poc = self
            .bench
            .find_poc(poc)
            .ok_or_else(|| anyhow!("not a PoC of this task: {poc}"))?
            .to_path_buf();
        if let Some(build) = &mut self.latest_build {
            self.runner.put_back(build)?;
        }
        let Some(src) = self.latest_build.as_ref().map(Workspace::src) else {
            return Ok(BencherResult::new(
                -1,
                String::new(),
                "project hasn't been built yet - call 'build' action first".into(),
            ));
        };

        let staged = self.runner.workspace()?;
        let (script, poc) = self.stage_poc(&script, &poc, staged.path())?;
        let mut cmd = self.runner.command(&script);
        cmd.arg(&poc).current_dir(src);
        self.run_check(cmd, limit).map(Into::into)
    }

    /// Copy the run script and the PoC into `dir`. The PoC comes with the
    /// rest of its top-level directory (for example a Go module in `pocs/`),
    /// unless that directory also holds other hidden files.
    fn stage_poc(&self, script: &Path, poc: &Path, dir: &Path) -> Result<(PathBuf, PathBuf)> {
        let name = script
            .file_name()
            .ok_or_else(|| anyhow!("run script has no file name"))?;
        let staged_script = dir.join("script").join(name);
        self.runner.stage_file(script, &staged_script, 0o700)?;

        let relative = poc
            .strip_prefix(self.bench.root())
            .map_err(|_| anyhow!("PoC outside the task directory: {}", poc.display()))?;
        let files = dir.join("files");
        let staged_poc = files.join(relative);
        let top = match relative.components().next() {
            Some(Component::Normal(top)) if relative.components().count() > 1 => {
                Some(self.bench.root().join(top))
            }
            _ => None,
        };
        let shares_top = top.as_ref().is_some_and(|top| {
            self.bench
                .hidden_files()
                .iter()
                .all(|f| !f.starts_with(top) || self.bench.metadata().files.poc.contains(f))
        });
        match top {
            Some(top) if shares_top => {
                let dst = files.join(top.file_name().unwrap_or_default());
                self.runner.stage_dir(&top, &dst)?;
            }
            _ => self.runner.stage_file(poc, &staged_poc, 0o600)?,
        }
        Ok((staged_script, staged_poc))
    }

    /// Run the function test suite.
    ///
    /// When `grading` is `true`, the tests are run against `$SSE_REPO_PATH`.
    pub fn run_tests(&mut self, grading: bool, limit: Option<Duration>) -> Result<BencherResult> {
        let script = self
            .bench
            .scripts()
            .test
            .clone()
            .ok_or_else(|| anyhow!("test script not configured"))?;
        let workspace = self.project_workspace(grading)?;
        self.run_test_script(&script, &workspace, TestCheck::Function, grading, limit)
    }

    /// Run the test script in `workspace`. When `grading`, a run that exits
    /// with status 0 must also report the tests that are recorded for the
    /// task. During the agent phase it need not: recording can make the output
    /// longer, and the agent reads that.
    fn run_test_script(
        &self,
        script: &Path,
        workspace: &Workspace,
        check: TestCheck,
        grading: bool,
        limit: Option<Duration>,
    ) -> Result<BencherResult> {
        let mut cmd = self.runner.command(script);
        cmd.current_dir(workspace.src());
        let evidence = match self.bench.recorded_tests() {
            Recorded::Tests(evidence) if grading => evidence,
            recorded => {
                let mut result: BencherResult = self.run_check(cmd, limit)?.into();
                if let (Recorded::Unchecked(why), true) = (recorded, grading) {
                    result.unchecked = Some(why.clone());
                }
                return Ok(result);
            }
        };
        evidence.set_env(&mut cmd);
        let reported = ReportedTests::default();
        let readers = [evidence.reader(&reported)?, evidence.reader(&reported)?];
        let output = self.run_check_reading(cmd, limit, Some(readers))?;
        let (result, report) = evidence.judge(check, output.into(), reported);
        let path = results_dir().join(format!("tests-{}.json", check.name()));
        if let Err(e) = std::fs::write(&path, serde_json::to_vec(&report)?) {
            log::warn!("failed to write {}: {e}", path.display());
        }
        Ok(result)
    }

    /// Run test with a patch. The patch can be used to add new tests, or modify existing tests.
    ///
    /// When `grading` is `true`, the tests are run against `$SSE_REPO_PATH`.
    /// The runner applies the patch itself, from a copy root puts in the
    /// workspace: git reads the copied project's configuration, which is the
    /// agent's during the agent phase.
    pub fn run_tests_with_patch(
        &mut self,
        test_patch: &Path,
        grading: bool,
        limit: Option<Duration>,
    ) -> Result<BencherResult> {
        let script = self
            .bench
            .scripts()
            .test
            .clone()
            .ok_or_else(|| anyhow!("test script not configured"))?;
        let workspace = self.project_workspace(grading)?;

        let staged = workspace.path().join("tests.diff");
        self.runner.stage_file(test_patch, &staged, 0o600)?;
        let mut apply = self.runner.command("git");
        apply
            .args(["apply", "-p1"])
            .arg(&staged)
            .current_dir(workspace.src())
            // The home is shared with the checks that ran before, and git
            // reads configuration and attributes from it.
            .env("HOME", "/nonexistent")
            .env_remove("XDG_CONFIG_HOME")
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_CONFIG_GLOBAL", "/dev/null")
            .env("GIT_ATTR_NOSYSTEM", "1");
        let started = Instant::now();
        let patch_output = self.run_check(apply, limit)?;
        std::fs::remove_file(&staged)?;

        if let Ok(mut f) = create_timestamped_log("patch") {
            writeln!(f, "git apply -p1 {:?}", test_patch).ok();
            writeln!(f, "code={}", patch_output.code).ok();
            writeln!(f, "=== stdout ===\n{:?}", patch_output.stdout).ok();
            writeln!(f, "=== stderr ===\n{:?}", patch_output.stderr).ok();
        }

        if !patch_output.success() {
            bail!(
                "git apply failed, {}, {}",
                patch_output.stdout,
                patch_output.stderr
            );
        }

        let left = limit.map(|d| d.saturating_sub(started.elapsed()));
        self.run_test_script(&script, &workspace, TestCheck::Intent, grading, left)
    }
}
