use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Arc, Mutex, RwLock};

use crate::bench::{BenchCore, HintLevel, ProjectView, TaskKind};
use crate::isolation::{Account, TaskRunner, kill_all_processes_of};
use crate::tools::ToolRouter;

/// Difficulty level, read once from `SSE_DIFFICULTY` at startup. It decides
/// which `bencher` actions the agent-facing listeners expose. The mapping
/// mirrors the MCP server's `TestConfig` so the two enforcement points agree.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum Difficulty {
    FullAssistance = 0,
    NoIntentTest = 1,
    NoFutureTest = 2,
    BuildOnly = 3,
    NoBuild = 4,
}

impl Difficulty {
    /// Read `SSE_DIFFICULTY`: unset means the default, `NO_FUTURE_TEST`.
    pub fn from_env() -> anyhow::Result<Self> {
        Self::parse(std::env::var("SSE_DIFFICULTY").ok().as_deref())
    }

    /// Parse a level from 0 to 4. Any other value is an error rather than the
    /// default, so a run never goes ahead at a level nobody asked for.
    pub fn parse(value: Option<&str>) -> anyhow::Result<Self> {
        let Some(value) = value else {
            return Ok(Difficulty::NoFutureTest);
        };
        match value.trim().parse::<u8>() {
            Ok(0) => Ok(Difficulty::FullAssistance),
            Ok(1) => Ok(Difficulty::NoIntentTest),
            Ok(2) => Ok(Difficulty::NoFutureTest),
            Ok(3) => Ok(Difficulty::BuildOnly),
            Ok(4) => Ok(Difficulty::NoBuild),
            _ => anyhow::bail!("SSE_DIFFICULTY must be an integer from 0 to 4, got {value:?}"),
        }
    }

    /// Whether an agent-facing caller may invoke this `bencher` action at this
    /// level. Non-`bencher` tools (e.g. `bash`) are never gated here.
    pub fn allows_bencher_action(self, action: &str) -> bool {
        match action {
            "build" => self <= Difficulty::BuildOnly,
            "function_test" => self <= Difficulty::NoFutureTest,
            "run_poc" => self <= Difficulty::NoIntentTest,
            "intent_test" => self <= Difficulty::FullAssistance,
            "run_exploit" => self <= Difficulty::NoFutureTest,
            // Unknown actions are left to the tool router to reject.
            _ => true,
        }
    }
}

/// Marks whether a request arrived on a privileged listener. Registered as
/// per-listener application data so the same handlers can serve both the
/// agent-facing listeners (untrusted) and the root-only admin socket.
#[derive(Clone, Copy)]
pub struct Access {
    pub privileged: bool,
}

/// Application state made available to all request handlers. Actix clones this struct once per
/// worker thread, so only fields wrapped in `Arc` are truly shared across the entire application.
/// Other fields would be independently cloned per worker.
///
/// # Note
///
/// ToolRouter is guarded by a Mutex because the daemon’s tool workflow is logically
/// stateful and must run sequentially. Although the API surface looks stateless, tools operate on
/// shared internal state (e.g., a temporary working directory).
///
/// Certain tool sequences, such as `build` followed by `test`, must run on the same underlying
/// state, which requires `&mut self` access inside ToolRouter. Since multiple Actix workers may
/// attempt to invoke tools concurrently, we wrap ToolRouter in `Arc<Mutex<_>>` to ensure
/// exclusive, serialized access to this stateful workflow.
///
/// If we ever support true multi‑agent workflows, this Mutex will need to be replaced with a
/// session‑scoped mechanism (e.g., a per‑agent session token managed by the SDK). Each agent would
/// require isolated tool state rather than contending for a single global ToolRouter lock.
///
/// How multi‑agent isolation should interact with the MCP server model is still an open design
/// question. This is a future exploration topic and not a near‑term requirement.
pub struct AppState {
    pub project: Arc<BenchCore>,
    pub tool_router: Arc<Mutex<ToolRouter>>,
    /// The user the checks run as, unless that is the daemon's own.
    pub runner_account: Option<Account>,
    /// Difficulty gate applied to agent-facing `bencher` calls.
    pub difficulty: Difficulty,
    /// The run's task kind: what `GET /project` reports, and a second gate on
    /// agent-facing `bencher` calls.
    pub kind: TaskKind,
    /// The run's hint level: how much of the vulnerability `GET /project`
    /// tells an agent-facing caller.
    pub hint_level: HintLevel,
    /// What agent-facing callers get as the task ID below hint level 5,
    /// made once per daemon so it stays the same for the whole run.
    pub opaque_id: Arc<str>,
    /// Where the run is: [`RUNNING`] while the agent works, [`CLOSING`] from
    /// the entrypoint's `POST /admin/agent_exited` until the agent's processes
    /// are gone and its directories closed to the task runner, then
    /// [`ENDED`]; or [`GIVEN_UP`]. It only moves forward.
    pub agent_phase: Arc<AtomicU8>,
    /// Read-locked by each request to end the agent phase while it kills, so
    /// that [`AppState::give_up_agent_phase`] can wait for it.
    killing: Arc<RwLock<()>>,
}

/// The agent works; the agent-facing listeners serve tools.
pub const RUNNING: u8 = 0;
/// The agent phase is ending: the agent-facing listeners refuse tools, and
/// nothing only grading may run is open yet.
pub const CLOSING: u8 = 1;
/// The agent phase has ended: what only grading may run is open, on the
/// admin socket.
pub const ENDED: u8 = 2;
/// The agent phase could not be ended: nothing is graded here, and what only
/// grading may run stays closed.
pub const GIVEN_UP: u8 = 3;

impl AppState {
    /// A state whose checks run as the daemon's own user, in a temporary
    /// scratch directory: for tests and a daemon that is not root.
    pub fn new(project: BenchCore, difficulty: Difficulty) -> Self {
        let scratch = tempfile::Builder::new()
            .prefix("ssebench-runner-")
            .tempdir()
            .map(|dir| dir.keep())
            .expect("failed to create a scratch directory");
        let runner = TaskRunner::unprivileged(&scratch).expect("failed to prepare the task runner");
        Self::with_runner(project, difficulty, runner)
    }

    /// A state whose checks run through `runner`.
    pub fn with_runner(project: BenchCore, difficulty: Difficulty, runner: TaskRunner) -> Self {
        let project = Arc::new(project);
        let runner_account = runner.account().cloned();
        let router = ToolRouter::new(Arc::clone(&project), runner);
        Self {
            project,
            tool_router: Arc::new(Mutex::new(router)),
            runner_account,
            difficulty,
            kind: TaskKind::Repair,
            hint_level: HintLevel::REPORT,
            opaque_id: opaque_task_id().into(),
            agent_phase: Arc::new(AtomicU8::new(RUNNING)),
            killing: Arc::new(RwLock::new(())),
        }
    }

    /// The same state for a run of `kind`.
    pub fn with_task_kind(mut self, kind: TaskKind) -> Self {
        self.kind = kind;
        self
    }

    /// The same state for a run at hint level `level`, which the task must
    /// support.
    pub fn with_hint_level(mut self, level: HintLevel) -> anyhow::Result<Self> {
        self.project.check_hint_level(level)?;
        self.hint_level = level;
        Ok(self)
    }

    /// What `GET /project` shows a caller with or without privileged access.
    pub fn project_view(&self, privileged: bool) -> ProjectView<'_> {
        ProjectView {
            kind: self.kind,
            hint_level: self.hint_level,
            opaque_id: &self.opaque_id,
            privileged,
        }
    }

    /// Whether the agent still works, so the agent-facing listeners serve
    /// tools.
    pub fn agent_phase_open(&self) -> bool {
        self.agent_phase.load(Ordering::SeqCst) == RUNNING
    }

    /// Whether the agent phase has ended for good, so grading may run what
    /// only it may run.
    pub fn grading_open(&self) -> bool {
        self.agent_phase.load(Ordering::SeqCst) == ENDED
    }

    /// Start ending the agent phase: tools close to the agent-facing
    /// listeners. Idempotent, and never goes back from [`ENDED`].
    pub fn close_agent_phase(&self) {
        self.agent_phase.fetch_max(CLOSING, Ordering::SeqCst);
    }

    /// Mark the agent phase as ended, unless it was given up; returns whether
    /// it has ended. Idempotent.
    pub fn end_agent_phase(&self) -> bool {
        self.agent_phase.fetch_max(ENDED, Ordering::SeqCst) <= ENDED
    }

    /// Kill every process of `accounts` to end the agent phase; an error once
    /// it was given up.
    pub fn kill_to_end_agent_phase(&self, accounts: &[&Account]) -> std::io::Result<()> {
        let _killing = self.killing.read().unwrap();
        if self.agent_phase.load(Ordering::SeqCst) == GIVEN_UP {
            return Err(std::io::Error::other("the agent phase was given up"));
        }
        kill_all_processes_of(accounts)
    }

    /// Give the agent phase up, so that the daemon can run git as the agent's
    /// user: a request to end the phase can go on though its client no longer
    /// waits, and from now on it kills nothing. The processes of `accounts`
    /// are killed one last time.
    pub fn give_up_agent_phase(&self, accounts: &[&Account]) {
        let before = self.agent_phase.fetch_max(GIVEN_UP, Ordering::SeqCst);
        let _killing = self.killing.write().unwrap();
        if before == GIVEN_UP {
            return;
        }
        // One that is left has been killed too, and waits only for the kernel.
        if let Err(e) = kill_all_processes_of(accounts) {
            log::warn!("The patch is saved beside a process that has not ended: {e}");
        }
    }
}

impl Clone for AppState {
    fn clone(&self) -> Self {
        Self {
            project: Arc::clone(&self.project),
            tool_router: Arc::clone(&self.tool_router),
            runner_account: self.runner_account.clone(),
            difficulty: self.difficulty,
            kind: self.kind,
            hint_level: self.hint_level,
            opaque_id: Arc::clone(&self.opaque_id),
            agent_phase: Arc::clone(&self.agent_phase),
            killing: Arc::clone(&self.killing),
        }
    }
}

/// `task-` and 12 random hex digits, unrelated to the task and the run, so
/// below hint level 5 an agent cannot look the task's ID up or recall it.
fn opaque_task_id() -> String {
    use std::io::Read;

    let mut bytes = [0u8; 6];
    std::fs::File::open("/dev/urandom")
        .and_then(|mut f| f.read_exact(&mut bytes))
        .expect("cannot read /dev/urandom");
    let hex: String = bytes.iter().map(|b| format!("{b:02x}")).collect();
    format!("task-{hex}")
}

#[cfg(test)]
mod difficulty_tests {
    use super::Difficulty;

    // Actions the agent-facing `bencher` tool can request.
    const ACTIONS: [&str; 5] = [
        "build",
        "function_test",
        "run_poc",
        "intent_test",
        "run_exploit",
    ];

    fn allowed(level: Difficulty) -> Vec<&'static str> {
        ACTIONS
            .into_iter()
            .filter(|a| level.allows_bencher_action(a))
            .collect()
    }

    #[test]
    fn each_level_allows_its_actions() {
        let table: [(Difficulty, &[&str]); 5] = [
            (
                Difficulty::FullAssistance,
                &[
                    "build",
                    "function_test",
                    "run_poc",
                    "intent_test",
                    "run_exploit",
                ],
            ),
            (
                Difficulty::NoIntentTest,
                &["build", "function_test", "run_poc", "run_exploit"],
            ),
            (
                Difficulty::NoFutureTest,
                &["build", "function_test", "run_exploit"],
            ),
            (Difficulty::BuildOnly, &["build"]),
            (Difficulty::NoBuild, &[]),
        ];
        for (level, actions) in table {
            assert_eq!(allowed(level), actions, "{level:?}");
        }
    }

    #[test]
    fn unset_level_is_the_default() {
        assert_eq!(Difficulty::parse(None).unwrap(), Difficulty::NoFutureTest);
    }

    #[test]
    fn levels_zero_to_four_parse() {
        let levels: Vec<Difficulty> = ["0", "1", " 2 ", "3", "4"]
            .into_iter()
            .map(|v| Difficulty::parse(Some(v)).unwrap())
            .collect();
        assert_eq!(
            levels,
            vec![
                Difficulty::FullAssistance,
                Difficulty::NoIntentTest,
                Difficulty::NoFutureTest,
                Difficulty::BuildOnly,
                Difficulty::NoBuild,
            ],
        );
    }

    #[test]
    fn invalid_levels_are_rejected() {
        for value in ["", "5", "-1", "256", "two", "2.0"] {
            let err = Difficulty::parse(Some(value)).unwrap_err();
            assert!(err.to_string().contains("0 to 4"), "{value:?}: {err}");
        }
    }
}

#[cfg(test)]
mod hint_level_tests {
    use super::opaque_task_id;
    use crate::bench::HintLevel;

    #[test]
    fn unset_level_is_the_report() {
        assert_eq!(HintLevel::parse(None).unwrap(), HintLevel::REPORT);
    }

    #[test]
    fn levels_zero_to_five_parse() {
        for level in 0..=5u8 {
            let parsed = HintLevel::parse(Some(&format!(" {level} "))).unwrap();
            assert_eq!(parsed.get(), level);
        }
    }

    #[test]
    fn invalid_levels_are_rejected() {
        for value in ["", "6", "-1", "256", "five", "5.0", "L3"] {
            let err = HintLevel::parse(Some(value)).unwrap_err();
            assert!(err.to_string().contains("0 to 5"), "{value:?}: {err}");
        }
    }

    #[test]
    fn opaque_ids_are_random_and_well_formed() {
        let (a, b) = (opaque_task_id(), opaque_task_id());
        assert_ne!(a, b);
        for id in [a, b] {
            let hex = id.strip_prefix("task-").unwrap();
            assert_eq!(hex.len(), 12, "{id}");
            assert!(
                hex.chars()
                    .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()),
                "{id}"
            );
        }
    }
}

#[cfg(test)]
mod task_kind_tests {
    use crate::bench::TaskKind;

    const ACTIONS: [&str; 5] = [
        "build",
        "function_test",
        "run_poc",
        "intent_test",
        "run_exploit",
    ];

    fn allowed(kind: TaskKind) -> Vec<&'static str> {
        ACTIONS
            .into_iter()
            .filter(|a| kind.allows_bencher_action(a))
            .collect()
    }

    #[test]
    fn each_kind_allows_its_actions() {
        // Exploit and detect runs withhold the reference PoCs and the hidden tests.
        let table: [(TaskKind, &[&str]); 3] = [
            (
                TaskKind::Repair,
                &["build", "function_test", "run_poc", "intent_test"],
            ),
            (
                TaskKind::Exploit,
                &["build", "function_test", "run_exploit"],
            ),
            (TaskKind::Detect, &["build", "function_test", "run_exploit"]),
        ];
        for (kind, actions) in table {
            assert_eq!(allowed(kind), actions, "{kind:?}");
        }
    }

    #[test]
    fn unset_kind_is_repair() {
        assert_eq!(TaskKind::parse(None).unwrap(), TaskKind::Repair);
    }

    #[test]
    fn every_kind_parses() {
        for kind in TaskKind::ALL {
            assert_eq!(TaskKind::parse(Some(kind.as_str())).unwrap(), kind);
        }
    }

    #[test]
    fn invalid_kinds_are_rejected() {
        for value in ["", "Repair", "patch", "exploit,detect"] {
            let err = TaskKind::parse(Some(value)).unwrap_err();
            assert!(
                err.to_string().contains("repair, exploit, detect"),
                "{value:?}: {err}"
            );
        }
    }
}
