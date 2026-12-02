use std::path::{Component, Path, PathBuf};

use anyhow::bail;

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

impl Metadata {
    /// The checks of the task-kind keys that `TaskMetadata` in the CLI makes,
    /// so the daemon never runs a config that `ssebench dataset validate`
    /// rejects. Both readers are tested against
    /// `tests/fixtures/task-config/`.
    pub fn check_task_kinds(&self) -> anyhow::Result<()> {
        if self.kinds.is_empty() {
            bail!("kinds: lists no kind");
        }
        if (1..self.kinds.len()).any(|i| self.kinds[..i].contains(&self.kinds[i])) {
            bail!("kinds: lists a kind more than once");
        }
        let sections = [
            (TaskKind::Repair, self.repair.is_some()),
            (TaskKind::Exploit, self.exploit.is_some()),
            (TaskKind::Detect, self.detect.is_some()),
        ];
        for (kind, present) in sections {
            if present && !self.kinds.contains(&kind) {
                bail!("{0}: the task does not list {0} in kinds", kind.as_str());
            }
        }
        if self.kinds.contains(&TaskKind::Exploit) {
            let missing: Vec<&str> = [
                ("scripts.build", self.scripts.build.is_some()),
                ("scripts.run", self.scripts.run.is_some()),
                ("files.poc", !self.files.poc.is_empty()),
                ("files.patch", self.files.patch.is_some()),
                ("exploit.interface", self.exploit.is_some()),
            ]
            .into_iter()
            .filter(|(_, present)| !present)
            .map(|(name, _)| name)
            .collect();
            if !missing.is_empty() {
                bail!("kinds: exploit needs {}", missing.join(", "));
            }
        }
        if self.kinds.contains(&TaskKind::Detect) && self.detect.is_none() {
            bail!("kinds: detect needs detect.reference");
        }
        for (name, path) in self.task_kind_paths() {
            let Some(path) = path else { continue };
            if path.as_os_str().to_string_lossy().trim().is_empty() {
                bail!("{name}: must not be empty");
            }
            if escapes(path) {
                bail!("{name}: {} is outside the task directory", path.display());
            }
        }
        if let Some(exploit) = &self.exploit {
            if exploit.timeout == 0 {
                bail!("exploit.timeout: must be greater than 0");
            }
            if let Some(first) = self.files.poc.first() {
                let poc = exploit.poc.as_ref().unwrap_or(first);
                if !self.files.poc.iter().any(|p| lexical(p) == lexical(poc)) {
                    bail!("exploit.poc: {} is not one of files.poc", poc.display());
                }
                if escapes(poc) {
                    bail!(
                        "exploit.poc: {} is outside the task directory",
                        poc.display()
                    );
                }
                if let Some(workspace) = &exploit.workspace {
                    // The agent gets a copy of the workspace, which must not be
                    // the task directory with its answers.
                    if lexical(workspace).is_empty() {
                        bail!(
                            "exploit.workspace: must be a directory below the task directory, not itself"
                        );
                    }
                    if !inside(poc, workspace) {
                        bail!(
                            "exploit.poc: {} is not inside exploit.workspace {}",
                            poc.display(),
                            workspace.display()
                        );
                    }
                }
            }
        }
        Ok(())
    }

    fn task_kind_paths(&self) -> [(&'static str, Option<&PathBuf>); 6] {
        [
            ("files.upstream_test", self.files.upstream_test.as_ref()),
            (
                "repair.interface",
                self.repair.as_ref().and_then(|r| r.interface.as_ref()),
            ),
            (
                "exploit.poc",
                self.exploit.as_ref().and_then(|e| e.poc.as_ref()),
            ),
            (
                "exploit.workspace",
                self.exploit.as_ref().and_then(|e| e.workspace.as_ref()),
            ),
            (
                "exploit.interface",
                self.exploit.as_ref().map(|e| &e.interface),
            ),
            (
                "detect.reference",
                self.detect.as_ref().map(|d| &d.reference),
            ),
        ]
    }
}

/// Whether `path` is below `directory`, once `.` and `..` are resolved, as
/// both are read relative to the task directory.
fn inside(path: &Path, directory: &Path) -> bool {
    let (path, directory) = (lexical(path), lexical(directory));
    path.len() > directory.len() && path.starts_with(&directory)
}

/// Whether a path relative to the task directory leaves it.
fn escapes(path: &Path) -> bool {
    path.is_absolute() || lexical(path).first().is_some_and(|p| p == "..")
}

/// A config path with `.` and `..` resolved lexically, as both config readers
/// compare paths; `normal_path` in bench/src/ssebench/tasks/metadata.py is the
/// same rule.
fn lexical(path: &Path) -> Vec<String> {
    let mut parts: Vec<String> = Vec::new();
    for component in path.components() {
        match component {
            Component::CurDir => {}
            Component::ParentDir if parts.last().is_some_and(|p| p != "..") => {
                parts.pop();
            }
            other => parts.push(other.as_os_str().to_string_lossy().into_owned()),
        }
    }
    parts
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

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::Path;

    use super::load_metadata;

    const FIXTURES: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/fixtures/task-config");

    fn judged(group: &str) -> Vec<(String, anyhow::Result<()>)> {
        let mut found: Vec<_> = fs::read_dir(Path::new(FIXTURES).join(group))
            .unwrap()
            .map(|e| e.unwrap().path())
            .collect();
        found.sort();
        assert!(!found.is_empty(), "no fixtures in {group}");
        found
            .into_iter()
            .map(|path| {
                let result = load_metadata(&fs::read_to_string(&path).unwrap())
                    .map_err(anyhow::Error::from)
                    .and_then(|m| m.check_task_kinds());
                (path.display().to_string(), result)
            })
            .collect()
    }

    #[test]
    fn valid_task_configs_load() {
        for (path, result) in judged("valid") {
            assert!(result.is_ok(), "{path}: {:?}", result.err());
        }
    }

    #[test]
    fn invalid_task_configs_are_rejected() {
        for (path, result) in judged("invalid") {
            let content = fs::read_to_string(&path).unwrap();
            let expected = content
                .lines()
                .nth(1)
                .and_then(|l| l.strip_prefix("# error: "))
                .unwrap_or_else(|| panic!("{path}: no `# error:` line"));
            match result {
                Ok(()) => panic!("{path} was accepted"),
                Err(e) => assert!(
                    format!("{e:#}").contains(expected),
                    "{path}: {e:#} does not say {expected:?}"
                ),
            }
        }
    }
}
