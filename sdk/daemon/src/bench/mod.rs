pub mod metadata;

use std::fs;
use std::path::{Path, PathBuf};

use anyhow::{Result, anyhow, bail};
use serde::Serialize;

use crate::tools::evidence::{Evidence, Recorded};

pub use metadata::{
    HintLevel, Hints, InterfaceItem, Metadata, PublicExploit, PublicMetadata,
    PublicTaskDescription, Scripts, TaskKind, check_plain_strings, load_hints, load_interface,
    load_metadata,
};

/// Describes which operations are available for the current benchmark case.
#[derive(Debug, Clone, Serialize)]
pub struct Capabilities {
    pub can_build: bool,
    pub can_run_poc: bool,
    pub poc_count: usize,
    pub has_function_test: bool,
    pub has_intent_test: bool,
}

#[derive(Debug, Clone)]
pub struct BenchCore {
    /// The task directory (`/ssebench`)
    root: PathBuf,
    metadata: Metadata,
    source_folder: PathBuf,
    /// Resolved (absolute) script paths for build, run, and test operations
    scripts: Scripts,
    /// Resolved absolute paths to crash report files (if configured)
    crash_report_files: Option<Vec<PathBuf>>,
    /// Resolved absolute path to the intent test patch (if configured)
    intent_test_file: Option<PathBuf>,
    /// Resolved absolute path to the ground truth patch (if configured)
    ground_truth_patch_file: Option<PathBuf>,
    /// The hints file's levels, if the task has one.
    hints: Option<Hints>,
    /// `repair.interface`, if the task has one.
    interface: Option<Vec<InterfaceItem>>,
    /// The tests that grading wants to see, if they are recorded.
    recorded_tests: Recorded,
}

/// Who asks for `GET /project`, and what the run allows them to see.
#[derive(Clone, Copy, Debug)]
pub struct ProjectView<'a> {
    pub kind: TaskKind,
    pub hint_level: HintLevel,
    /// The ID that callers on the agent-facing listeners get below level 5.
    pub opaque_id: &'a str,
    /// A caller on the admin socket: the grader, which needs the PoC paths.
    pub privileged: bool,
}

impl BenchCore {
    /// Create a new ProjectCore from a SSEBench folder.
    pub fn new(ssebench_folder: impl AsRef<Path>) -> Result<Self> {
        let project_path = ssebench_folder.as_ref();
        let metadata_file = project_path.join("config.yaml");

        // Check project directory
        if !project_path.exists() || !project_path.is_dir() {
            bail!("project directory not found: {}", project_path.display());
        }

        // Check metadata file
        if !metadata_file.exists() || !metadata_file.is_file() {
            bail!("metadata file not found: {}", metadata_file.display());
        }

        // Load metadata
        let mut metadata = load_metadata_from_file(&metadata_file)?;

        // Validate PoCs
        metadata.files.poc = metadata
            .files
            .poc
            .iter()
            .map(|p| {
                let f = project_path.join(p);
                if !f.is_file() {
                    bail!("PoC file not found or not a file: {}", f.display());
                }
                Ok(f)
            })
            .collect::<Result<Vec<_>, _>>()?;

        // Resolve crash report paths (best-effort; missing files are silently skipped)
        let crash_report_files = metadata
            .task_description
            .crash_report
            .as_ref()
            .map(|reports| {
                reports
                    .iter()
                    .map(|p| project_path.join(p))
                    .collect::<Vec<_>>()
            });

        // Validate source directory
        let source_folder = metadata.source.clone();
        if !source_folder.is_dir() {
            bail!("source directory not found: {}", source_folder.display());
        }

        // Validate and resolve script paths
        let scripts = Scripts {
            build: resolve_script(project_path, &metadata.scripts.build)?,
            run: resolve_script(project_path, &metadata.scripts.run)?,
            test: resolve_script(project_path, &metadata.scripts.test)?,
        };

        // Resolve optional file paths
        let intent_test_file = metadata
            .files
            .intent_test
            .as_ref()
            .map(|p| project_path.join(p));
        let ground_truth_patch_file = metadata.files.patch.as_ref().map(|p| project_path.join(p));

        let hints = metadata
            .hints
            .as_ref()
            .map(|p| {
                let file = project_path.join(p);
                fs::read_to_string(&file)
                    .map_err(anyhow::Error::from)
                    .and_then(|text| load_hints(&text))
                    .map_err(|e| anyhow!("hints file {}: {e:#}", file.display()))
            })
            .transpose()?;
        let interface = metadata
            .repair
            .as_ref()
            .and_then(|r| r.interface.as_ref())
            .map(|p| {
                let file = project_path.join(p);
                fs::read_to_string(&file)
                    .map_err(anyhow::Error::from)
                    .and_then(|text| load_interface(&text))
                    .map_err(|e| anyhow!("repair.interface {}: {e:#}", file.display()))
            })
            .transpose()?;

        let recorded_tests = Evidence::of_task(&metadata.id, project_path)?;

        Ok(BenchCore {
            root: project_path.to_path_buf(),
            metadata,
            source_folder,
            scripts,
            crash_report_files,
            intent_test_file,
            ground_truth_patch_file,
            hints,
            interface,
            recorded_tests,
        })
    }

    /// The tests that grading wants to see, if they are recorded.
    pub fn recorded_tests(&self) -> &Recorded {
        &self.recorded_tests
    }

    /// The task directory
    pub fn root(&self) -> &Path {
        &self.root
    }

    /// Files that must not reach the agent or the runner: the config, the
    /// reference patch, the hidden tests, the proofs of concept, and what the
    /// hint level may withhold: the hints file, the reports and the
    /// interface, which `GET /project` shows as the level allows.
    pub fn hidden_files(&self) -> Vec<PathBuf> {
        let files = &self.metadata.files;
        let mut hidden = vec![self.root.join("config.yaml")];
        let reference_finding = self.metadata.detect.as_ref().map(|d| &d.reference);
        let interface = self
            .metadata
            .repair
            .as_ref()
            .and_then(|r| r.interface.as_ref());
        hidden.extend(
            [
                files.patch.as_ref(),
                files.intent_test.as_ref(),
                files.security_test.as_ref(),
                files.upstream_test.as_ref(),
                reference_finding,
                self.metadata.hints.as_ref(),
                interface,
            ]
            .into_iter()
            .flatten()
            .map(|p| self.root.join(p)),
        );
        hidden.extend(files.poc.iter().cloned());
        hidden.extend(self.crash_report_files.iter().flatten().cloned());
        hidden
    }

    /// The hint levels the task supports: 0 to 5 with a hints file, else 0
    /// and 5, which need nothing from it.
    pub fn supports_hint_level(&self, level: HintLevel) -> bool {
        self.hints.is_some() || HintLevel::WITHOUT_HINTS.contains(&level)
    }

    /// Refuse a hint level the task does not support.
    pub fn check_hint_level(&self, level: HintLevel) -> Result<()> {
        if !self.supports_hint_level(level) {
            bail!(
                "task {} has no hints file, so it supports hint levels 0 and 5 only, not {}",
                self.metadata.id,
                level.get()
            );
        }
        Ok(())
    }

    /// The report files, which `GET /project` shows the agent.
    pub fn report_files(&self) -> &[PathBuf] {
        self.crash_report_files.as_deref().unwrap_or_default()
    }

    /// The configured PoC that `poc` names, as an absolute path or relative
    /// to the task directory. Anything else is refused, so a caller cannot
    /// make the run script read some other file.
    pub fn find_poc(&self, poc: &str) -> Option<&Path> {
        let wanted = self.root.join(poc);
        self.metadata
            .files
            .poc
            .iter()
            .find(|p| **p == wanted)
            .map(PathBuf::as_path)
    }

    /// The exploit settings with absolute paths, when the task declares
    /// `exploit`.
    pub fn exploit(&self) -> Option<ExploitTarget> {
        let config = self.metadata.exploit.as_ref()?;
        let poc = match &config.poc {
            Some(poc) => self.root.join(poc),
            None => self.metadata.files.poc.first()?.clone(),
        };
        Some(ExploitTarget {
            poc,
            workspace: config.workspace.as_ref().map(|w| self.root.join(w)),
            interface: self.root.join(&config.interface),
            timeout: std::time::Duration::from_secs(config.timeout),
        })
    }

    /// Get reference to metadata
    pub fn metadata(&self) -> &Metadata {
        &self.metadata
    }

    /// Get source folder path
    pub fn source_folder(&self) -> &Path {
        &self.source_folder
    }

    /// Get resolved script paths
    pub fn scripts(&self) -> &Scripts {
        &self.scripts
    }

    /// Get intention test file path if available
    pub fn intent_test_patch(&self) -> Option<&Path> {
        self.intent_test_file.as_deref()
    }

    /// Get ground truth patch file path if available
    /// Note: This is the "answer" and should ONLY be exposed to WebUI, never to agents
    pub fn ground_truth_patch_file(&self) -> Option<&Path> {
        self.ground_truth_patch_file.as_deref()
    }

    /// The hints file's levels, if the task has one.
    pub fn hints(&self) -> Option<&Hints> {
        self.hints.as_ref()
    }

    /// The reference finding of a `detect` task, if the task has one. Like the
    /// reference patch, it must never reach the agent.
    pub fn reference_finding_file(&self) -> Option<PathBuf> {
        self.metadata
            .detect
            .as_ref()
            .map(|d| self.root.join(&d.reference))
    }

    /// Build the public metadata view of the run, including script and report
    /// file contents. Below hint level 5 an agent-facing caller gets neither
    /// the report, the PoC paths nor the real task ID; the admin socket gets
    /// them for grading.
    pub fn public_metadata(&self, view: ProjectView<'_>) -> PublicMetadata {
        let read_lossy =
            |p: &PathBuf| String::from_utf8_lossy(&fs::read(p).unwrap_or_default()).into_owned();

        let build_script = self.scripts.build.as_ref().map(&read_lossy);
        let test_script = self.scripts.test.as_ref().map(&read_lossy);
        let full = view.privileged || view.hint_level.shows_report();

        let task_description = full.then(|| {
            let td = &self.metadata.task_description;
            PublicTaskDescription {
                issue: td.issue.clone(),
                crash_report: self
                    .crash_report_files
                    .as_ref()
                    .map(|reports| reports.iter().map(&read_lossy).collect()),
                bug_description: td.bug_description.clone(),
            }
        });

        let exploit = self
            .exploit()
            .filter(|_| view.kind.uses_exploit())
            .map(|target| PublicExploit {
                poc: target.poc_name(),
                interface: read_lossy(&target.interface),
                timeout: target.timeout.as_secs(),
            });

        PublicMetadata {
            id: if full {
                self.metadata.id.clone()
            } else {
                view.opaque_id.to_string()
            },
            project: self.metadata.project.clone(),
            language: self.metadata.language.clone(),
            source: self.metadata.source.clone(),
            task_description,
            poc: if full {
                self.metadata.files.poc.clone()
            } else {
                Vec::new()
            },
            build_script,
            test_script,
            kind: view.kind,
            hint_level: view.hint_level,
            hints: self.hints.as_ref().and_then(|h| h.text(view.hint_level)),
            interface: if view.kind == TaskKind::Repair {
                self.interface.clone()
            } else {
                None
            },
            exploit,
        }
    }

    /// Compute capabilities for the current benchmark case.
    pub fn capabilities(&self) -> Capabilities {
        let has_test_script = self.scripts.test.is_some();
        Capabilities {
            can_build: self.scripts.build.is_some(),
            can_run_poc: self.scripts.run.is_some() && !self.metadata.files.poc.is_empty(),
            poc_count: self.metadata.files.poc.len(),
            has_function_test: has_test_script,
            has_intent_test: has_test_script && self.intent_test_file.is_some(),
        }
    }
}

/// Where the agent's proof of concept goes and how it is run, from the
/// task's `exploit` section.
#[derive(Debug, Clone)]
pub struct ExploitTarget {
    /// The reference PoC that the agent's file stands in for.
    pub poc: PathBuf,
    /// The directory of support files that the PoC runs in, if any.
    pub workspace: Option<PathBuf>,
    /// The Markdown that tells the agent how its file is run.
    pub interface: PathBuf,
    /// How long one run of the run script may take.
    pub timeout: std::time::Duration,
}

impl ExploitTarget {
    /// The deliverable's file name: the reference PoC's.
    pub fn poc_name(&self) -> String {
        self.poc
            .file_name()
            .map(|n| n.to_string_lossy().into_owned())
            .unwrap_or_default()
    }
}

/// Load metadata from a file path.
fn load_metadata_from_file(metadata_file: &Path) -> Result<Metadata> {
    let contents = fs::read_to_string(metadata_file)?;
    check_plain_strings(&contents).map_err(|e| anyhow!("invalid config: {e}"))?;
    let metadata = load_metadata(&contents).map_err(|e| anyhow!("invalid config: {}", e))?;
    metadata
        .check_task_kinds()
        .map_err(|e| anyhow!("invalid config: {e}"))?;
    Ok(metadata)
}

/// Resolve an optional script path relative to the project directory.
///
/// Returns `Ok(Some(absolute_path))` if the script is configured and the file exists,
/// `Ok(None)` if the script is not configured, or an error if the file does not exist.
fn resolve_script(project_path: &Path, script: &Option<PathBuf>) -> Result<Option<PathBuf>> {
    match script {
        Some(rel_path) => {
            let full_path = project_path.join(rel_path);
            if full_path.is_file() {
                Ok(Some(full_path))
            } else {
                bail!("script not found: {}", full_path.display())
            }
        }
        None => Ok(None),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn task(extra: &str) -> (tempfile::TempDir, BenchCore) {
        task_in(tempfile::tempdir().unwrap(), extra, "")
    }

    fn task_in(
        dir: tempfile::TempDir,
        extra: &str,
        description: &str,
    ) -> (tempfile::TempDir, BenchCore) {
        try_task_in(dir, extra, description).unwrap()
    }

    fn try_task_in(
        dir: tempfile::TempDir,
        extra: &str,
        description: &str,
    ) -> Result<(tempfile::TempDir, BenchCore)> {
        let source = dir.path().join("src");
        fs::create_dir_all(&source).unwrap();
        fs::create_dir_all(dir.path().join("pocs")).unwrap();
        fs::write(dir.path().join("pocs/poc.go"), "package main\n").unwrap();
        fs::create_dir_all(dir.path().join("scripts")).unwrap();
        for script in ["build.sh", "run.sh"] {
            fs::write(dir.path().join("scripts").join(script), "#!/bin/sh\n").unwrap();
        }
        let config = format!(
            "id: t\nproject: p\nlanguage: go\nsource: {}\n\
             task_description:\n  bug_description: b\n{description}{extra}",
            source.display()
        );
        fs::write(dir.path().join("config.yaml"), config).unwrap();
        let bench = BenchCore::new(dir.path())?;
        Ok((dir, bench))
    }

    #[test]
    fn a_config_without_kinds_is_a_repair_task() {
        let (_dir, bench) = task("scripts: {}\nfiles: {}\n");
        let m = bench.metadata();
        assert_eq!(m.kinds, vec![TaskKind::Repair]);
        assert!(m.repair.is_none() && m.exploit.is_none() && m.detect.is_none());
    }

    #[test]
    fn reads_the_task_kind_keys_and_hides_their_reference_material() {
        let dir = tempfile::tempdir().unwrap();
        fs::write(
            dir.path().join("interface.yaml"),
            "- {package: p, name: F, signature: func F(), meaning: Does F.}\n",
        )
        .unwrap();
        let (dir, bench) = task_in(
            dir,
            "scripts:\n  build: scripts/build.sh\n  run: scripts/run.sh\n\
             files:\n  patch: diffs/patch.diff\n  poc: [pocs/poc.go]\n  upstream_test: diffs/test.upstream.diff\n\
             kinds: [repair, exploit, detect]\n\
             repair:\n  interface: interface.yaml\n\
             exploit:\n  poc: pocs/poc.go\n  workspace: pocs\n  interface: reports/poc_interface.md\n\
             detect:\n  reference: reference/finding.yaml\n\
             notes: maintainers only\n",
            "",
        );
        let m = bench.metadata();
        assert_eq!(
            m.kinds,
            vec![TaskKind::Repair, TaskKind::Exploit, TaskKind::Detect]
        );
        let exploit = m.exploit.as_ref().unwrap();
        assert_eq!(exploit.timeout, 300);
        assert_eq!(exploit.interface, Path::new("reports/poc_interface.md"));
        assert_eq!(m.notes.as_deref(), Some("maintainers only"));
        let hidden = bench.hidden_files();
        for file in ["diffs/test.upstream.diff", "reference/finding.yaml"] {
            assert!(
                hidden.contains(&dir.path().join(file)),
                "{file} is not hidden"
            );
        }
        assert!(!hidden.contains(&dir.path().join("reports/poc_interface.md")));
    }

    fn view(kind: TaskKind, level: u8, privileged: bool) -> ProjectView<'static> {
        ProjectView {
            kind,
            hint_level: HintLevel::parse(Some(&level.to_string())).unwrap(),
            opaque_id: "task-0123456789ab",
            privileged,
        }
    }

    #[test]
    fn the_public_view_names_the_run_kind() {
        let (_dir, bench) = task("scripts: {}\nfiles: {}\n");
        for kind in TaskKind::ALL {
            assert_eq!(bench.public_metadata(view(kind, 5, false)).kind, kind);
        }
    }

    const HINTS: &str =
        "class: the class\nfile: the file\nfunction: the function\nissue: the issue\n";

    /// A task with hints, a report, a PoC and an interface.
    fn hinted_task() -> (tempfile::TempDir, BenchCore) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir_all(root.join("reports")).unwrap();
        fs::write(root.join("reports/report.txt"), "the report\n").unwrap();
        fs::write(root.join("hints.yaml"), HINTS).unwrap();
        fs::write(
            root.join("interface.yaml"),
            "- package: p\n  name: F\n  signature: func F()\n  meaning: Does F.\n",
        )
        .unwrap();
        let extra = "scripts:\n  build: scripts/build.sh\n  run: scripts/run.sh\n\
                     files:\n  poc: [pocs/poc.go]\n\
                     hints: hints.yaml\n\
                     repair:\n  interface: interface.yaml\n";
        task_in(dir, extra, "  crash_report: [reports/report.txt]\n")
    }

    #[test]
    fn below_level_5_the_view_has_the_levels_hints_and_no_report_poc_or_id() {
        let (_dir, bench) = hinted_task();
        let expected = [
            None,
            Some("the class"),
            Some("the class\n\nthe file"),
            Some("the class\n\nthe file\n\nthe function"),
            Some("the class\n\nthe file\n\nthe function\n\nthe issue"),
        ];
        for (level, hints) in expected.into_iter().enumerate() {
            let p = bench.public_metadata(view(TaskKind::Repair, level as u8, false));
            assert_eq!(p.hints.as_deref(), hints, "level {level}");
            assert!(p.task_description.is_none(), "level {level}");
            assert!(p.poc.is_empty(), "level {level}");
            assert_eq!(p.id, "task-0123456789ab", "level {level}");
            assert_eq!(p.interface.as_ref().map(Vec::len), Some(1), "level {level}");
        }
        let full = bench.public_metadata(view(TaskKind::Repair, 5, false));
        assert_eq!(full.id, "t");
        assert_eq!(full.poc.len(), 1);
        let report = full.task_description.unwrap().crash_report.unwrap();
        assert_eq!(report, vec!["the report\n".to_string()]);
        assert_eq!(full.hints.unwrap().matches("\n\n").count(), 3);
    }

    #[test]
    fn the_admin_view_keeps_what_grading_needs() {
        let (_dir, bench) = hinted_task();
        let p = bench.public_metadata(view(TaskKind::Repair, 0, true));
        assert_eq!(p.id, "t");
        assert_eq!(p.poc.len(), 1);
        assert!(p.task_description.is_some());
        assert!(p.hints.is_none());
    }

    #[test]
    fn the_interface_is_shown_in_repair_runs_only() {
        let (_dir, bench) = hinted_task();
        for kind in [TaskKind::Exploit, TaskKind::Detect] {
            assert!(
                bench
                    .public_metadata(view(kind, 5, false))
                    .interface
                    .is_none()
            );
        }
    }

    #[test]
    fn a_task_without_hints_supports_levels_0_and_5() {
        let (_dir, bench) = task("scripts: {}\nfiles: {}\n");
        let supported: Vec<u8> = (0..=5)
            .filter(|l| {
                let level = HintLevel::parse(Some(&l.to_string())).unwrap();
                bench.check_hint_level(level).is_ok()
            })
            .collect();
        assert_eq!(supported, vec![0, 5]);
        let (_dir, hinted) = hinted_task();
        for l in 0..=5 {
            let level = HintLevel::parse(Some(&l.to_string())).unwrap();
            assert!(hinted.check_hint_level(level).is_ok(), "level {l}");
        }
    }

    #[test]
    fn hint_material_is_hidden_from_the_runner() {
        let (dir, bench) = hinted_task();
        let hidden = bench.hidden_files();
        for file in ["hints.yaml", "interface.yaml", "reports/report.txt"] {
            assert!(
                hidden.contains(&dir.path().join(file)),
                "{file} is not hidden"
            );
        }
    }

    #[test]
    fn a_malformed_hints_file_stops_the_daemon() {
        for (hints, why) in [
            ("class: c\nfile: f\nfunction: fn\n", "missing issue"),
            (
                "class: c\nfile: f\nfunction: fn\nissue: ' '\n",
                "empty issue",
            ),
            (
                "class: c\nfile: f\nfunction: fn\nissue: i\nL5: x\n",
                "unknown key",
            ),
        ] {
            let dir = tempfile::tempdir().unwrap();
            fs::write(dir.path().join("hints.yaml"), hints).unwrap();
            let err = try_task_in(dir, "scripts: {}\nfiles: {}\nhints: hints.yaml\n", "")
                .err()
                .unwrap_or_else(|| panic!("{why}: accepted"));
            assert!(err.to_string().contains("hints file"), "{why}: {err}");
        }
    }
}
