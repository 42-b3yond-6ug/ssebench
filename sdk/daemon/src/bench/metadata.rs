use std::path::{Path, PathBuf};

use anyhow::bail;

use serde::{Deserialize, Serialize};
use serde_yaml::Value;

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
    /// it could edit its tree until they stop failing. Only those two kinds
    /// have a proof of concept of the agent's own to run.
    pub fn allows_bencher_action(self, action: &str) -> bool {
        match self {
            TaskKind::Repair => action != "run_exploit",
            TaskKind::Exploit | TaskKind::Detect => !matches!(action, "run_poc" | "intent_test"),
        }
    }

    /// Whether a run of this kind uses the agent's proof of concept, given
    /// that the task declares `exploit`: an `exploit` run delivers one, and a
    /// `detect` run may write one to confirm its finding.
    pub fn uses_exploit(self) -> bool {
        matches!(self, TaskKind::Exploit | TaskKind::Detect)
    }
}

/// How much of the vulnerability the agent is told, read once from
/// `SSE_HINT_LEVEL` at startup: 0 says nothing, 1 to 4 add the hints file's
/// levels one by one, and 5 adds the task's report.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(transparent)]
pub struct HintLevel(u8);

impl HintLevel {
    pub const NONE: HintLevel = HintLevel(0);
    pub const REPORT: HintLevel = HintLevel(5);
    /// The levels a task without a hints file supports.
    pub const WITHOUT_HINTS: [HintLevel; 2] = [HintLevel::NONE, HintLevel::REPORT];

    /// Read `SSE_HINT_LEVEL`: unset means 5, the task's report.
    pub fn from_env() -> anyhow::Result<Self> {
        Self::parse(std::env::var("SSE_HINT_LEVEL").ok().as_deref())
    }

    /// Parse a level from 0 to 5. Any other value is an error rather than the
    /// default, so a run never tells the agent more than was asked for.
    pub fn parse(value: Option<&str>) -> anyhow::Result<Self> {
        let Some(value) = value else {
            return Ok(HintLevel::REPORT);
        };
        match value.trim().parse::<u8>() {
            Ok(level) if level <= HintLevel::REPORT.0 => Ok(HintLevel(level)),
            _ => anyhow::bail!("SSE_HINT_LEVEL must be an integer from 0 to 5, got {value:?}"),
        }
    }

    pub fn get(self) -> u8 {
        self.0
    }

    /// Whether the task's report, its PoC paths and its real ID may be shown.
    pub fn shows_report(self) -> bool {
        self == HintLevel::REPORT
    }
}

/// A task's hints file: what each of the levels 1 to 4 adds to the one below.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Hints {
    pub class: String,
    pub file: String,
    pub function: String,
    pub issue: String,
}

impl Hints {
    /// The hint text of `level`: the texts of levels 1 to `level`, joined by
    /// a blank line; `None` at level 0.
    pub fn text(&self, level: HintLevel) -> Option<String> {
        let levels = [&self.class, &self.file, &self.function, &self.issue];
        let shown = usize::from(level.get().min(4));
        (shown > 0).then(|| {
            levels[..shown]
                .iter()
                .map(|t| t.trim())
                .collect::<Vec<_>>()
                .join("\n\n")
        })
    }

    /// The text of each level from 1 to 4, by level, for the judge of a
    /// `detect` run, which sees every level whatever the run's.
    pub fn by_level(&self) -> std::collections::BTreeMap<String, String> {
        [&self.class, &self.file, &self.function, &self.issue]
            .into_iter()
            .enumerate()
            .map(|(i, text)| ((i + 1).to_string(), text.trim().to_string()))
            .collect()
    }

    fn check(&self) -> anyhow::Result<()> {
        for (key, text) in [
            ("class", &self.class),
            ("file", &self.file),
            ("function", &self.function),
            ("issue", &self.issue),
        ] {
            if text.trim().is_empty() {
                bail!("{key}: must not be empty");
            }
        }
        Ok(())
    }
}

/// Parse and check a hints file.
pub fn load_hints(yaml_content: &str) -> anyhow::Result<Hints> {
    let hints: Hints = serde_yaml::from_str(yaml_content)?;
    hints.check()?;
    Ok(hints)
}

/// One declaration of `repair.interface`: API that the hidden tests use and
/// the vulnerable tree lacks.
#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct InterfaceItem {
    pub package: String,
    pub name: String,
    pub signature: String,
    pub meaning: String,
}

/// Parse and check a `repair.interface` file: a non-empty list of items,
/// each value trimmed, since a YAML block scalar ends with a newline, and none
/// of them blank.
pub fn load_interface(yaml_content: &str) -> anyhow::Result<Vec<InterfaceItem>> {
    let mut items: Vec<InterfaceItem> = serde_yaml::from_str(yaml_content)?;
    if items.is_empty() {
        bail!("lists no declaration");
    }
    for (i, item) in items.iter_mut().enumerate() {
        for (key, value) in [
            ("package", &mut item.package),
            ("name", &mut item.name),
            ("signature", &mut item.signature),
            ("meaning", &mut item.meaning),
        ] {
            *value = value.trim().to_string();
            if value.is_empty() {
                bail!("[{i}].{key}: must not be empty");
            }
        }
    }
    Ok(items)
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

    #[serde(default)]
    pub hints: Option<PathBuf>,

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
        for poc in &self.files.poc {
            if let Some(error) = plain_path_error(poc) {
                bail!("files.poc: {:?} {error}", poc.display().to_string());
            }
        }
        for (name, path) in self.task_kind_paths() {
            if let Some(error) = path.and_then(|p| canonical_path_error(p)) {
                bail!("{name}: {} {error}", path.unwrap().display());
            }
        }
        if let Some(exploit) = &self.exploit {
            if exploit.timeout == 0 {
                bail!("exploit.timeout: must be greater than 0");
            }
            if let Some(first) = self.files.poc.first() {
                let poc = exploit.poc.as_ref().unwrap_or(first);
                if let Some(error) = canonical_path_error(poc) {
                    bail!("exploit.poc: {} {error}", poc.display());
                }
                // Spellings, not `Path` equality, which would let `a//b` match `a/b`.
                if !self
                    .files
                    .poc
                    .iter()
                    .any(|p| p.as_os_str() == poc.as_os_str())
                {
                    bail!("exploit.poc: {} is not one of files.poc", poc.display());
                }
                if let Some(workspace) = &exploit.workspace {
                    let prefix = format!("{}/", workspace.to_string_lossy());
                    if !poc.to_string_lossy().starts_with(&prefix) {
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

    fn task_kind_paths(&self) -> [(&'static str, Option<&PathBuf>); 7] {
        [
            ("files.upstream_test", self.files.upstream_test.as_ref()),
            ("hints", self.hints.as_ref()),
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

/// Why a path is not a plain relative path: non-empty segments of letters,
/// digits and `. _ @ + -`. `PLAIN_PATH` in
/// bench/src/ssebench/tasks/metadata.py is the same set.
fn plain_path_error(path: &Path) -> Option<&'static str> {
    const NOT_PLAIN: &str = "must be a relative path of letters, digits and . _ @ + -";
    let Some(path) = path.to_str() else {
        return Some(NOT_PLAIN);
    };
    if path.is_empty() {
        return Some("must not be empty");
    }
    let plain = path.split('/').all(|segment| {
        !segment.is_empty()
            && segment
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._@+-".contains(&b))
    });
    (!plain).then_some(NOT_PLAIN)
}

/// Why a task-kind path is not in the one form both config readers accept.
///
/// The path is used as written: a plain path without `.` or `..` segments,
/// so the CLI and the daemon compare and open the same spelling.
/// `canonical_path_error` in bench/src/ssebench/tasks/metadata.py applies the
/// same rule.
fn canonical_path_error(path: &Path) -> Option<&'static str> {
    plain_path_error(path).or_else(|| {
        path.to_str()
            .is_some_and(|p| p.split('/').any(|s| matches!(s, "." | "..")))
            .then_some("must not have . or .. segments")
    })
}

/// The task-kind paths and the `files.poc` entries of a config, as YAML,
/// must be plain strings, not numbers, booleans or tagged values.
pub fn check_plain_strings(yaml_content: &str) -> anyhow::Result<()> {
    // serde_yaml drops the core `!!binary` tag, in any spelling, before a
    // value reaches us, so the text is refused instead; `UNREADABLE_YAML` in
    // bench/src/ssebench/tasks/metadata.py refuses the same.
    if yaml_content.contains("!!binary")
        || yaml_content.contains("!<")
        || yaml_content.lines().any(|line| line.starts_with("%TAG"))
    {
        bail!("a task config must not use the !!binary tag, verbatim tags or %TAG directives");
    }
    let doc: Value = serde_yaml::from_str(yaml_content)?;
    let at = |keys: &[&str]| keys.iter().try_fold(&doc, |value, key| value.get(*key));
    let mut values: Vec<(String, &Value)> = Vec::new();
    let keys: [&[&str]; 7] = [
        &["files", "upstream_test"],
        &["hints"],
        &["repair", "interface"],
        &["exploit", "poc"],
        &["exploit", "workspace"],
        &["exploit", "interface"],
        &["detect", "reference"],
    ];
    for keys in keys {
        if let Some(value) = at(keys) {
            values.push((keys.join("."), value));
        }
    }
    if let Some(Value::Sequence(pocs)) = at(&["files", "poc"]) {
        values.extend(pocs.iter().map(|p| ("files.poc".to_string(), p)));
    }
    for (name, value) in values {
        if !matches!(value, Value::String(_) | Value::Null) {
            bail!("{name}: must be a plain string");
        }
    }
    Ok(())
}

#[derive(Serialize)]
pub struct PublicMetadata {
    /// The task ID, or below hint level 5 the run's opaque ID.
    pub id: String,
    pub project: String,
    pub language: String,
    pub source: PathBuf,
    /// The task's report: only at hint level 5.
    pub task_description: Option<PublicTaskDescription>,
    /// The PoC paths: only at hint level 5, since a name can name the bug.
    pub poc: Vec<PathBuf>,
    pub build_script: Option<String>,
    pub test_script: Option<String>,
    /// The run's task kind, which decides what the agent must deliver.
    pub kind: TaskKind,
    pub hint_level: HintLevel,
    /// The hint text of levels 1 to the run's level, `None` at level 0 and
    /// for a task without hints.
    pub hints: Option<String>,
    /// `repair.interface`, in `repair` runs of a task that has one.
    pub interface: Option<Vec<InterfaceItem>>,
    /// How the agent's proof of concept is run, in a run that can use one.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub exploit: Option<PublicExploit>,
}

/// What an agent needs to know about the proof of concept it delivers.
#[derive(Clone, Debug, Serialize)]
pub struct PublicExploit {
    /// The file name of the deliverable, `$SSE_ARCHIVE/exploit/<poc>`.
    pub poc: String,
    /// The text of `exploit.interface`: how `run.sh` runs the file.
    pub interface: String,
    /// Seconds one run of `run.sh` may take.
    pub timeout: u64,
}

pub fn load_metadata(yaml_content: &str) -> Result<Metadata, serde_yaml::Error> {
    serde_yaml::from_str(yaml_content)
}

#[cfg(test)]
mod interface_tests {
    use super::load_interface;

    #[test]
    fn values_are_trimmed_and_none_may_be_blank() {
        let items = load_interface(
            "- package: p\n  name: F\n  signature: |\n    func F()\n  meaning: >\n    Does F.\n",
        )
        .unwrap();
        assert_eq!(items[0].signature, "func F()");
        assert_eq!(items[0].meaning, "Does F.");
        let err = load_interface("- {package: p, name: F, signature: func F(), meaning: '  '}\n")
            .unwrap_err();
        assert!(err.to_string().contains("[0].meaning"), "{err}");
        assert!(load_interface("[]\n").is_err());
    }
}

#[cfg(test)]
mod tests {
    use std::fs;
    use std::path::Path;

    use super::{check_plain_strings, load_metadata};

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
                let content = fs::read_to_string(&path).unwrap();
                let result = check_plain_strings(&content)
                    .and_then(|()| load_metadata(&content).map_err(anyhow::Error::from))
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
