use std::path::PathBuf;

use serde::{Deserialize, Serialize};

/// What a run asks the agent to do with the task's vulnerability, read once
/// from `SSE_TASK_KIND` at startup; a task lists the kinds it supports.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum TaskKind {
    Repair,
    Exploit,
    Detect,
}

impl TaskKind {
    pub const ALL: [TaskKind; 3] = [TaskKind::Repair, TaskKind::Exploit, TaskKind::Detect];

    /// Read `SSE_TASK_KIND`: unset means `repair`.
    pub fn from_env() -> anyhow::Result<Self> {
        Self::parse(std::env::var("SSE_TASK_KIND").ok().as_deref())
    }

    /// Parse a kind. Any other value, the empty string included, is an error
    /// rather than the default, so a run never goes ahead as a kind nobody
    /// asked for.
    pub fn parse(value: Option<&str>) -> anyhow::Result<Self> {
        let Some(value) = value else {
            return Ok(TaskKind::Repair);
        };
        Self::ALL
            .into_iter()
            .find(|kind| kind.as_str() == value.trim())
            .ok_or_else(|| {
                anyhow::anyhow!(
                    "SSE_TASK_KIND must be one of repair, exploit, detect, got {value:?}"
                )
            })
    }

    pub fn as_str(self) -> &'static str {
        match self {
            TaskKind::Repair => "repair",
            TaskKind::Exploit => "exploit",
            TaskKind::Detect => "detect",
        }
    }

    /// Whether an agent-facing caller may invoke this `bencher` action in a
    /// run of this kind, at any difficulty level. The reference PoCs and the
    /// hidden tests would tell an `exploit` or `detect` run where the bug is:
    /// it could edit its tree until they stop failing.
    pub fn allows_bencher_action(self, action: &str) -> bool {
        match self {
            TaskKind::Repair => true,
            TaskKind::Exploit | TaskKind::Detect => !matches!(action, "run_poc" | "intent_test"),
        }
    }
}

fn default_kinds() -> Vec<TaskKind> {
    vec![TaskKind::Repair]
}

/// Public view of task description with crash report contents instead of paths.
#[derive(Clone, Debug, Serialize)]
pub struct PublicTaskDescription {
    pub issue: Option<String>,
    /// Crash report file contents (read from disk by the daemon).
    pub crash_report: Option<Vec<String>>,
    pub bug_description: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct TaskDescription {
    #[serde(default)]
    pub issue: Option<String>,
    #[serde(default, rename = "crash_report")]
    pub crash_report: Option<Vec<PathBuf>>,
    #[serde(default)]
    pub bug_description: Option<String>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Files {
    #[serde(default)]
    pub patch: Option<PathBuf>,
    #[serde(default, rename = "future_test")]
    pub intent_test: Option<PathBuf>,
    #[serde(default)]
    pub security_test: Option<PathBuf>,
    #[serde(default)]
    pub upstream_test: Option<PathBuf>,
    #[serde(default)]
    pub poc: Vec<PathBuf>,
}

/// Settings of `repair` runs.
#[derive(Clone, Debug, Deserialize)]
pub struct RepairConfig {
    #[serde(default)]
    pub interface: Option<PathBuf>,
}

/// Settings of `exploit` runs.
#[derive(Clone, Debug, Deserialize)]
pub struct ExploitConfig {
    #[serde(default)]
    pub poc: Option<PathBuf>,
    #[serde(default)]
    pub workspace: Option<PathBuf>,
    pub interface: PathBuf,
    #[serde(default = "default_exploit_timeout")]
    pub timeout: u64,
}

fn default_exploit_timeout() -> u64 {
    300
}

/// Settings of `detect` runs.
#[derive(Clone, Debug, Deserialize)]
pub struct DetectConfig {
    pub reference: PathBuf,
}

/// Script paths for build, run (PoC execution), and test operations.
#[derive(Clone, Debug, Deserialize)]
pub struct Scripts {
    #[serde(default)]
    pub build: Option<PathBuf>,
    #[serde(default)]
    pub run: Option<PathBuf>,
    #[serde(default)]
    pub test: Option<PathBuf>,
}

#[derive(Clone, Debug, Deserialize)]
pub struct Metadata {
    pub id: String,
    pub project: String,

    // Operational Fields
    pub language: String,
    pub source: PathBuf,
    pub task_description: TaskDescription,
    pub scripts: Scripts,
    pub files: Files,

    // Informative Fields
    #[serde(default)]
    pub sanitizer: Option<String>,
    #[serde(default, rename = "type")]
    pub bug_type: Option<String>,
    #[serde(default)]
    pub binary: Option<String>,
    #[serde(default)]
    pub trigger_commit: Option<String>,
    #[serde(default)]
    pub patch_commit: Option<String>,
    #[serde(default)]
    pub reference: Option<Vec<String>>,

    // Task kinds
    #[serde(default = "default_kinds")]
    pub kinds: Vec<TaskKind>,
    #[serde(default)]
    pub repair: Option<RepairConfig>,
    #[serde(default)]
    pub exploit: Option<ExploitConfig>,
    #[serde(default)]
    pub detect: Option<DetectConfig>,
    #[serde(default)]
    pub notes: Option<String>,
}

#[derive(Serialize)]
pub struct PublicMetadata {
    pub id: String,
    pub project: String,
    pub language: String,
    pub source: PathBuf,
    pub task_description: PublicTaskDescription,
    pub poc: Vec<PathBuf>,
    pub build_script: Option<String>,
    pub test_script: Option<String>,
    /// The run's task kind, which decides what the agent must deliver.
    pub kind: TaskKind,
}

pub fn load_metadata(yaml_content: &str) -> Result<Metadata, serde_yaml::Error> {
    serde_yaml::from_str(yaml_content)
}
