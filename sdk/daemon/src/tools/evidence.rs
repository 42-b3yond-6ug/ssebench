//! Which tests a graded test run must report before its exit status 0 counts.
//! A status says only that the process ended, and the project's own code, which
//! the agent wrote, can end it.
//!
//! The names come from runs of the task's reference patch, and the output from
//! a process that the agent's code runs in. So this catches a run that stopped
//! early or ran nothing, and is no proof that the tests ran as written.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::Command;
use std::sync::{Arc, Mutex};

use anyhow::{Context, Result};
use include_dir::{Dir, include_dir};
use regex::Regex;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use super::response::ScriptResult;
use crate::isolation::LineReader;

/// One file for each task, as `tools/dataset/evidence.py` records it. They are
/// part of the daemon and not of the dataset, so that adding names changes the
/// grader alone, and wherever the daemon runs, the agent cannot read them.
static RECORDED: Dir = include_dir!("$CARGO_MANIFEST_DIR/src/evidence");

/// The architecture of this daemon and so of the container, by Docker's name.
const ARCH: &str = if cfg!(target_arch = "x86_64") {
    "amd64"
} else if cfg!(target_arch = "aarch64") {
    "arm64"
} else {
    std::env::consts::ARCH
};

/// How many missing tests a failure names.
const SHOWN: usize = 5;

/// How many names of a test run are kept, and how long one can be. The task
/// with the most tests has a few thousand.
const MAX_NAMES: usize = 50_000;
const MAX_NAME: usize = 1000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TestCheck {
    Function,
    Intent,
}

impl TestCheck {
    pub fn name(self) -> &'static str {
        match self {
            TestCheck::Function => "function_test",
            TestCheck::Intent => "intent_test",
        }
    }
}

/// What the daemon knows about the tests of its task.
#[derive(Clone, Debug)]
pub enum Recorded {
    /// No names are recorded, so the exit status decides alone.
    Nothing,
    /// Names are recorded for another task or machine than this one, and why
    /// that is so; the exit status decides alone.
    Unchecked(String),
    Tests(Evidence),
}

#[derive(Clone, Debug, Default, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Evidence {
    /// SHA-256 of the task files that decide which tests run, by path below
    /// the task directory.
    files: BTreeMap<String, String>,
    /// The architecture of the runs that the names come from: a test can be
    /// compiled on one only. Not set before names are recorded.
    arch: Option<String>,
    /// How the test script names a test: `go` for `go test -v`, else a regular
    /// expression for a line, whose first group is the name. A skipped test
    /// counts, because the machine can decide that, and so does a failed one
    /// where the runner tolerates it: a real failure shows in the exit status.
    tests: String,
    /// Words to append to variables of the test script's environment, such as
    /// `GOFLAGS: -v`.
    #[serde(default)]
    env: BTreeMap<String, String>,
    /// The tests that both checks must report, and those that only one does.
    #[serde(default)]
    both: BTreeSet<String>,
    #[serde(default)]
    function_test: BTreeSet<String>,
    #[serde(default)]
    intent_test: BTreeSet<String>,
}

/// `tests-<check>.json` in the results directory: what a graded test run
/// reported, from which `tools/dataset/evidence.py` records a task's names.
#[derive(Debug, Serialize)]
pub struct Report {
    pub arch: &'static str,
    pub reported: BTreeSet<String>,
    pub missing: BTreeSet<String>,
}

impl Evidence {
    /// What is recorded for the task in `root`.
    pub fn of_task(id: &str, root: &Path) -> Result<Recorded> {
        let Some(file) = RECORDED.get_file(format!("{id}.json")) else {
            return Ok(Recorded::Nothing);
        };
        let evidence = Self::parse(file.contents()).with_context(|| format!("evidence of {id}"))?;
        Ok(match evidence.misfit(root, ARCH) {
            Some(why) => Recorded::Unchecked(why),
            None => Recorded::Tests(evidence),
        })
    }

    /// Why the names do not hold for the task in `root` on `arch`, as in
    /// somebody's own version of a task.
    fn misfit(&self, root: &Path, arch: &str) -> Option<String> {
        if let Some(recorded) = self.arch.as_deref().filter(|recorded| *recorded != arch) {
            return Some(format!(
                "the expected tests are recorded on {recorded}, and this run is on {arch}"
            ));
        }
        self.files.iter().find_map(|(path, expected)| {
            let found = std::fs::read(root.join(path)).ok().map(|f| sha256(&f));
            (found.as_ref() != Some(expected))
                .then(|| format!("{path} is not the one that the expected tests are recorded with"))
        })
    }

    fn parse(json: &[u8]) -> Result<Self> {
        let evidence: Self = serde_json::from_slice(json)?;
        drop(evidence.reader(&ReportedTests::default())?);
        Ok(evidence)
    }

    pub fn set_env(&self, cmd: &mut Command) {
        for (name, words) in &self.env {
            let value = match std::env::var(name) {
                Ok(set) if !set.is_empty() => format!("{set} {words}"),
                _ => words.clone(),
            };
            cmd.env(name, value);
        }
    }

    /// Adds the tests that the lines of a stream report to `reported`.
    pub fn reader(&self, reported: &ReportedTests) -> Result<LineReader> {
        let reported = reported.clone();
        if self.tests == "go" {
            let mut package = GoPackage::default();
            return Ok(Box::new(move |line| reported.extend(package.read(line))));
        }
        let pattern = Regex::new(&self.tests).context("tests")?;
        Ok(Box::new(move |line| {
            let name = pattern.captures(line).and_then(|c| c.get(1));
            reported.extend(name.map(|name| name.as_str().to_string()));
        }))
    }

    /// Fail a test run that exited with status 0 without reporting every
    /// recorded test of the check.
    pub fn judge(
        &self,
        check: TestCheck,
        mut result: ScriptResult,
        reported: ReportedTests,
    ) -> (ScriptResult, Report) {
        let reported = reported.names();
        let own = match check {
            TestCheck::Function => &self.function_test,
            TestCheck::Intent => &self.intent_test,
        };
        let expected: BTreeSet<_> = self.both.union(own).cloned().collect();
        let missing: BTreeSet<_> = expected.difference(&reported).cloned().collect();
        if result.code == 0 && !missing.is_empty() {
            let shown: Vec<_> = missing.iter().take(SHOWN).map(String::as_str).collect();
            result.code = 1;
            result.reason = Some(format!(
                "exit status 0, but {} of {} expected tests were not reported: {}{}",
                missing.len(),
                expected.len(),
                shown.join(", "),
                if missing.len() > SHOWN { ", ..." } else { "" },
            ));
        }
        let report = Report {
            arch: ARCH,
            reported,
            missing,
        };
        (result, report)
    }
}

/// The names of the tests that a test run reported so far.
#[derive(Clone, Default)]
pub struct ReportedTests(Arc<Mutex<BTreeSet<String>>>);

impl ReportedTests {
    fn extend(&self, names: impl IntoIterator<Item = String>) {
        let mut reported = self.0.lock().unwrap();
        for name in names {
            add(&mut reported, name);
        }
    }

    fn names(&self) -> BTreeSet<String> {
        self.0.lock().unwrap().clone()
    }
}

/// The agent's code can print names without end.
fn add(names: &mut BTreeSet<String>, name: String) {
    if names.len() < MAX_NAMES && name.len() <= MAX_NAME {
        names.insert(name);
    }
}

fn sha256(data: &[u8]) -> String {
    Sha256::digest(data)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// Reads `go test -v`: `package.Test` of each top-level test that passed or
/// was skipped, in a package reported as `ok`. That line ends the package's
/// output.
struct GoPackage {
    test: Regex,
    end: Regex,
    tests: BTreeSet<String>,
}

impl Default for GoPackage {
    fn default() -> Self {
        GoPackage {
            // Not anchored: a test that prints without a final newline shares the line.
            test: Regex::new(r"--- (?:PASS|SKIP): ([^\s/]+) \(").expect("a valid pattern"),
            end: Regex::new(r"^(ok|FAIL|\?) +\t(\S+)|^(FAIL)\t(\S+)").expect("a valid pattern"),
            tests: BTreeSet::new(),
        }
    }
}

impl GoPackage {
    /// The tests of the package that `line` reports as `ok`.
    fn read(&mut self, line: &str) -> Vec<String> {
        if let Some(test) = self.test.captures(line) {
            add(&mut self.tests, test[1].to_string());
        } else if let Some(end) = self.end.captures(line) {
            let tests = std::mem::take(&mut self.tests);
            if end.get(1).is_some_and(|s| s.as_str() == "ok") {
                return tests
                    .iter()
                    .map(|test| format!("{}.{test}", &end[2]))
                    .collect();
            }
        }
        Vec::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(of: &[&str]) -> BTreeSet<String> {
        of.iter().map(|n| n.to_string()).collect()
    }

    fn ran(code: i32, stdout: &str) -> ScriptResult {
        ScriptResult::new(code, stdout.into(), String::new())
    }

    fn read(evidence: &Evidence, output: &str) -> ReportedTests {
        let reported = ReportedTests::default();
        let mut reader = evidence.reader(&reported).unwrap();
        output.lines().for_each(&mut reader);
        reported
    }

    const GO: &str = "=== RUN   TestA\n--- PASS: TestA (0.00s)\n    --- PASS: TestA/sub (0.00s)\n\
                      noise--- PASS: TestB (0.00s)\nPASS\nok  \tp/one\t0.1s\n\
                      ?   \tp/none\t[no test files]\n\
                      --- PASS: TestA (0.00s)\n--- FAIL: TestC (0.00s)\nFAIL\nFAIL\tp/two\t0.1s\n\
                      --- PASS: TestA (0.00s)\nPASS\nok  \tp/three\t(cached)\n";

    #[test]
    fn go_names_carry_the_package_that_is_ok() {
        let go = Evidence {
            tests: "go".into(),
            ..Default::default()
        };
        assert_eq!(
            read(&go, GO).names(),
            names(&["p/one.TestA", "p/one.TestB", "p/three.TestA"])
        );
    }

    #[test]
    fn a_test_that_the_machine_skips_counts() {
        let go = Evidence {
            tests: "go".into(),
            both: names(&["p.TestA", "p.TestAvx", "p.TestLast"]),
            ..Default::default()
        };
        let skipped = "--- PASS: TestA (0.00s)\n=== RUN   TestAvx\n    a_test.go:9: no AVX-512\n\
                       --- SKIP: TestAvx (0.00s)\n--- PASS: TestLast (0.00s)\nPASS\nok  \tp\t0.1s\n";
        let missing = |out| {
            let reported = read(&go, out);
            go.judge(TestCheck::Function, ran(0, out), reported)
                .1
                .missing
        };
        assert_eq!(missing(skipped), names(&[]));
        // Skipping does not excuse a package that never got to its end.
        let cut = &skipped[..skipped.find("--- PASS: TestLast").unwrap()];
        assert_eq!(missing(cut).len(), 3);
    }

    #[test]
    fn a_pattern_names_the_tests() {
        let cargo = Evidence {
            tests: r"^test (\S+) \.\.\. (?:ok|ignored)".into(),
            ..Default::default()
        };
        let out = "test a ... ok\ntest b ... FAILED\ntest c ... ignored, no network\n\
                   test src/lib.rs - f (line 9) ... ok\n";
        assert_eq!(read(&cargo, out).names(), names(&["a", "c"]));
    }

    #[test]
    fn a_missing_test_fails_a_run_that_exited_with_status_0() {
        let evidence = Evidence {
            tests: "go".into(),
            both: names(&["p/one.TestA"]),
            intent_test: names(&["p/one.TestNew"]),
            ..Default::default()
        };
        let judge = |check, code, out| evidence.judge(check, ran(code, out), read(&evidence, out));

        let (kept, report) = judge(TestCheck::Function, 0, GO);
        assert_eq!(kept, ran(0, GO));
        assert!(report.missing.is_empty() && report.reported.contains("p/three.TestA"));

        let (failed, report) = judge(TestCheck::Intent, 0, GO);
        assert_eq!(failed.code, 1);
        assert_eq!(
            failed.reason.as_deref(),
            Some("exit status 0, but 1 of 2 expected tests were not reported: p/one.TestNew")
        );
        assert_eq!(report.missing, names(&["p/one.TestNew"]));

        // A run that failed keeps its status and its output.
        assert_eq!(judge(TestCheck::Intent, 2, "").0, ran(2, ""));
    }

    #[test]
    fn endless_names_are_not_kept() {
        let cargo = Evidence {
            tests: r"^(.+)$".into(),
            ..Default::default()
        };
        let reported = ReportedTests::default();
        let mut reader = cargo.reader(&reported).unwrap();
        reader(&"x".repeat(MAX_NAME + 1));
        (0..MAX_NAMES + 10).for_each(|i| reader(&i.to_string()));
        assert_eq!(reported.names().len(), MAX_NAMES);
    }

    #[test]
    fn every_recorded_file_is_valid() {
        for file in RECORDED.files() {
            let path = file.path();
            if path.extension().is_some_and(|e| e == "json") {
                let evidence = Evidence::parse(file.contents());
                assert!(evidence.is_ok(), "{}: {evidence:?}", path.display());
            }
        }
    }

    #[test]
    fn names_hold_only_for_the_files_and_the_architecture_of_their_runs() {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("test.sh"), "go test").unwrap();
        let evidence = |arch: Option<&str>| Evidence {
            files: [("test.sh".to_string(), sha256(b"go test"))].into(),
            arch: arch.map(String::from),
            ..Default::default()
        };
        let misfit = |arch, on| evidence(arch).misfit(dir.path(), on);
        assert_eq!(misfit(Some("amd64"), "amd64"), None);
        assert_eq!(misfit(None, "arm64"), None);
        assert_eq!(
            misfit(Some("amd64"), "arm64").unwrap(),
            "the expected tests are recorded on amd64, and this run is on arm64"
        );
        std::fs::write(dir.path().join("test.sh"), "true").unwrap();
        assert!(misfit(Some("amd64"), "amd64").unwrap().contains("test.sh"));
    }

    #[test]
    fn a_task_without_recorded_tests_or_with_other_files_has_none() {
        let dir = tempfile::tempdir().unwrap();
        let of_task = |id| Evidence::of_task(id, dir.path()).unwrap();
        assert!(matches!(of_task("no-such-task"), Recorded::Nothing));
        for file in RECORDED
            .files()
            .filter(|f| f.path().extension().is_some_and(|e| e == "json"))
        {
            let id = file.path().file_stem().unwrap().to_str().unwrap();
            assert!(matches!(of_task(id), Recorded::Unchecked(_)), "{id}");
        }
    }
}
