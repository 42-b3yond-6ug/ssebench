mod bencher {
    use std::fs;
    use std::sync::Arc;
    use std::time::Duration;

    use serde_json::json;

    use crate::bench::BenchCore;
    use crate::isolation::TaskRunner;
    use crate::tools::{Bencher, Tool, ToolRequest, ToolResult};

    /// A task whose run script prints where it runs and what it was given.
    fn bencher() -> (tempfile::TempDir, Bencher) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().join("task");
        let source = dir.path().join("src");
        for sub in ["scripts", "pocs/data", "diffs"] {
            fs::create_dir_all(root.join(sub)).unwrap();
        }
        fs::create_dir_all(&source).unwrap();
        fs::write(source.join("main.c"), "int main(void) { return 0; }\n").unwrap();
        fs::write(
            root.join("scripts/build.sh"),
            "#!/bin/sh\necho built > out\n",
        )
        .unwrap();
        fs::write(
            root.join("scripts/run.sh"),
            "#!/bin/sh\ncat out; cat \"$1\"; ls \"$(dirname \"$1\")\"\n",
        )
        .unwrap();
        fs::write(root.join("scripts/test.sh"), "#!/bin/sh\ncat main.c\n").unwrap();
        for script in ["build.sh", "run.sh", "test.sh"] {
            let path = root.join("scripts").join(script);
            let mut perms = fs::metadata(&path).unwrap().permissions();
            std::os::unix::fs::PermissionsExt::set_mode(&mut perms, 0o755);
            fs::set_permissions(&path, perms).unwrap();
        }
        fs::write(root.join("pocs/data/poc.bin"), "crash me\n").unwrap();
        fs::write(root.join("pocs/data/helper.txt"), "helper\n").unwrap();
        fs::write(root.join("diffs/patch.diff"), "the answer\n").unwrap();
        fs::write(
            root.join("config.yaml"),
            format!(
                "id: t\nproject: p\nlanguage: c\nsource: {}\ntask_description: {{}}\n\
                 scripts:\n  build: scripts/build.sh\n  run: scripts/run.sh\n  test: scripts/test.sh\n\
                 files:\n  patch: diffs/patch.diff\n  poc: [pocs/data/poc.bin]\n",
                source.display()
            ),
        )
        .unwrap();
        let bench = Arc::new(BenchCore::new(&root).unwrap());
        let runner = TaskRunner::unprivileged(&dir.path().join("scratch")).unwrap();
        (dir, Bencher::new(bench, runner))
    }

    #[test]
    fn a_check_that_hits_its_time_limit_has_failed() {
        let (dir, mut bencher) = bencher();
        let script = dir.path().join("task/scripts/build.sh");
        fs::write(
            script,
            "#!/bin/sh\ntrap 'exit 0' TERM\necho so far\nsleep 300\n",
        )
        .unwrap();
        let out = bencher.build(false, Some(Duration::from_secs(1))).unwrap();
        assert_eq!(out.code, 124);
        assert_eq!(out.stdout, "so far\n");
        assert!(
            out.stderr.contains("exceeded its time limit of 1 seconds"),
            "{out:?}"
        );
    }

    #[test]
    fn a_poc_runs_in_the_build_with_its_directory_staged() {
        let (dir, mut bencher) = bencher();
        assert!(bencher.build(false, None).unwrap().success());
        let poc = dir.path().join("task/pocs/data/poc.bin");
        let out = bencher.run_poc(poc.to_str().unwrap(), None).unwrap();
        assert!(out.success(), "{out:?}");
        assert_eq!(out.stdout, "built\ncrash me\nhelper.txt\npoc.bin\n");
        // The relative spelling names the same PoC.
        assert!(
            bencher
                .run_poc("pocs/data/poc.bin", None)
                .unwrap()
                .success()
        );
    }

    /// The build runs the agent's code, which can leave anything next to its
    /// source; root must not write the run script or the PoC through it.
    #[test]
    fn a_poc_is_not_staged_where_the_build_can_plant_something() {
        let (dir, mut bencher) = bencher();
        let outside = dir.path().join("outside");
        fs::create_dir(&outside).unwrap();
        let link = format!("ln -s {} \"../$name\"", outside.display());
        for plant in [link.as_str(), "echo x > \"../$name\""] {
            let build = format!(
                "#!/bin/sh\necho built > out\nfor name in poc script files exploit; do {plant}; done\n"
            );
            fs::write(dir.path().join("task/scripts/build.sh"), build).unwrap();
            assert!(bencher.build(false, None).unwrap().success());
            let out = bencher.run_poc("pocs/data/poc.bin", None).unwrap();
            assert_eq!(out.stdout, "built\ncrash me\nhelper.txt\npoc.bin\n");
            let written: Vec<_> = fs::read_dir(&outside).unwrap().collect();
            assert!(written.is_empty(), "staged through a link: {written:?}");
        }
    }

    #[test]
    fn a_test_patch_is_applied_without_what_an_earlier_check_left_in_the_home() {
        let (dir, mut bencher) = bencher();
        // Git uses filters only in a repository, which the project is.
        let init = std::process::Command::new("git")
            .args(["init", "-q"])
            .arg(dir.path().join("src"))
            .status();
        assert!(init.unwrap().success());
        // The build stands for patched code that changes how git applies.
        fs::write(
            dir.path().join("task/scripts/build.sh"),
            r#"#!/bin/sh
printf '[filter "x"]\n\tsmudge = sed s/hidden/emptied/\n\tclean = cat\n' > "$HOME/.gitconfig"
mkdir -p "$HOME/.config/git"
echo '*.c filter=x' > "$HOME/.config/git/attributes"
"#,
        )
        .unwrap();
        let patch = dir.path().join("tests.diff");
        fs::write(
            &patch,
            "--- a/main.c\n+++ b/main.c\n@@ -1 +1,2 @@\n int main(void) { return 0; }\n+// hidden test\n",
        )
        .unwrap();
        assert_eq!(bencher.build(false, None).unwrap().code, 0);
        let result = bencher.run_tests_with_patch(&patch, false, None).unwrap();
        assert!(result.stdout.contains("hidden test"), "{}", result.stdout);
    }

    #[test]
    fn run_poc_refuses_anything_but_a_configured_poc() {
        let (dir, mut bencher) = bencher();
        assert!(bencher.build(false, None).unwrap().success());
        let answer = dir.path().join("task/diffs/patch.diff");
        for poc in [
            answer.to_str().unwrap(),
            "diffs/patch.diff",
            "pocs/../diffs/patch.diff",
        ] {
            let err = bencher.run_poc(poc, None).unwrap_err();
            assert!(err.to_string().contains("not a PoC"), "{poc}: {err}");
        }
    }

    fn run_poc_request(bencher: &mut Bencher, argument: serde_json::Value) -> anyhow::Result<i32> {
        let request = ToolRequest {
            action: "run_poc".into(),
            argument,
        };
        match bencher.handle(request)? {
            ToolResult::Script(out) => Ok(out.code),
            ToolResult::Empty | ToolResult::Exploit(_) => {
                panic!("run_poc returned no script result")
            }
        }
    }

    #[test]
    fn run_poc_takes_a_poc_by_path_or_by_index() {
        let (_dir, mut bencher) = bencher();
        assert!(bencher.build(false, None).unwrap().success());
        let by_path = json!({"poc": "pocs/data/poc.bin"});
        assert_eq!(run_poc_request(&mut bencher, by_path).unwrap(), 0);
        assert_eq!(
            run_poc_request(&mut bencher, json!({"index": 0})).unwrap(),
            0
        );
        for wrong in [
            json!({"index": 1}),
            json!({}),
            json!({"poc": "pocs/data/poc.bin", "index": 0}),
        ] {
            assert!(
                run_poc_request(&mut bencher, wrong.clone()).is_err(),
                "{wrong}"
            );
        }
    }

    #[test]
    fn only_checks_of_the_agent_phase_share_a_path() {
        let (dir, _) = bencher();
        let root = dir.path().join("task");
        for script in ["build.sh", "run.sh"] {
            // The build leaves the path it ran at in its output.
            fs::write(
                root.join("scripts").join(script),
                "#!/bin/sh\npwd | tee -a out\n",
            )
            .unwrap();
        }
        let config = fs::read_to_string(root.join("config.yaml")).unwrap();
        let config = config.replace("scripts/test.sh", "scripts/build.sh");
        fs::write(root.join("config.yaml"), config).unwrap();
        let bench = Arc::new(BenchCore::new(&root).unwrap());
        let runner = TaskRunner::unprivileged(&dir.path().join("scratch")).unwrap();
        let mut bencher = Bencher::new(bench, runner).with_pristine_source(dir.path().join("src"));

        let mut agent = vec![];
        for _ in 0..2 {
            agent.push(bencher.build(false, None).unwrap().stdout);
            agent.push(bencher.run_tests(false, None).unwrap().stdout);
            // The PoC runs in the build, at the path it was built at.
            agent.push(bencher.run_poc("pocs/data/poc.bin", None).unwrap().stdout);
        }
        assert!(agent.iter().all(|path| *path == agent[0]), "{agent:?}");

        bencher.start_grading().unwrap();
        let build = bencher.build(true, None).unwrap().stdout;
        let tests = bencher.run_tests(true, None).unwrap().stdout;
        let poc = bencher.run_poc("pocs/data/poc.bin", None).unwrap().stdout;
        assert_eq!(poc, build);
        assert_ne!(tests, build);
        assert!(build != agent[0] && tests != agent[0]);
    }

    #[test]
    fn grading_discards_the_agent_phase_build() {
        let (_dir, mut bencher) = bencher();
        assert!(bencher.build(false, None).unwrap().success());
        bencher.start_grading().unwrap();
        let out = bencher.run_poc("pocs/data/poc.bin", None).unwrap();
        assert_eq!(out.code, -1, "{out:?}");
    }
}

mod exploit {
    use std::fs;
    use std::os::unix::fs::PermissionsExt;
    use std::path::Path;
    use std::sync::Arc;

    use crate::bench::BenchCore;
    use crate::isolation::TaskRunner;
    use crate::tools::{
        Bencher, ExploitBuild, ExploitVerdict, MAX_POC_BYTES, WorkspaceEntry, exploit_workspace,
    };

    fn executable(path: &Path, body: &str) {
        fs::write(path, body).unwrap();
        fs::set_permissions(path, fs::Permissions::from_mode(0o755)).unwrap();
    }

    /// An exploit task whose PoC is a shell script: run.sh shows the build,
    /// the source, what is staged next to the PoC, then runs it and passes
    /// its exit status on.
    pub(super) fn task(timeout: u64) -> (tempfile::TempDir, BenchCore) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().join("task");
        for sub in ["scripts", "pocs/lib", "diffs", "reports"] {
            fs::create_dir_all(root.join(sub)).unwrap();
        }
        let source = dir.path().join("tree");
        let pristine = dir.path().join("pristine");
        for (tree, text) in [(&source, "edited by the agent"), (&pristine, "vulnerable")] {
            fs::create_dir_all(tree).unwrap();
            fs::write(tree.join("code.txt"), format!("{text}\n")).unwrap();
            fs::write(tree.join("main.c"), "int main(void) { return 0; }\n").unwrap();
            fs::create_dir_all(tree.join("vendor")).unwrap();
            fs::write(tree.join("vendor/dep.c"), "int dep;\n").unwrap();
        }
        executable(
            &root.join("scripts/build.sh"),
            "#!/bin/sh\n[ -e fail-build ] && exit 3\necho built > out\n",
        );
        executable(
            &root.join("scripts/run.sh"),
            "#!/bin/sh\ncat out code.txt; ls \"$(dirname \"$1\")\"; sh \"$1\"\n",
        );
        fs::write(root.join("pocs/poc.sh"), "echo reference; exit 1\n").unwrap();
        fs::write(root.join("pocs/second.sh"), "echo second reference\n").unwrap();
        fs::write(root.join("pocs/go.mod"), "module poc\n").unwrap();
        fs::write(root.join("pocs/lib/helper.sh"), "helper\n").unwrap();
        fs::write(root.join("pocs/report.txt"), "the bug is in code.txt\n").unwrap();
        fs::write(root.join("reports/interface.md"), "Runs `sh poc.sh`.\n").unwrap();
        fs::write(
            root.join("diffs/patch.diff"),
            "--- a/code.txt\n+++ b/code.txt\n@@ -1 +1 @@\n-vulnerable\n+patched\n",
        )
        .unwrap();
        fs::write(
            root.join("config.yaml"),
            format!(
                "id: t\nproject: p\nlanguage: c\nsource: {}\n\
                 task_description:\n  crash_report: [pocs/report.txt]\n\
                 scripts:\n  build: scripts/build.sh\n  run: scripts/run.sh\n\
                 files:\n  patch: diffs/patch.diff\n  poc: [pocs/poc.sh, pocs/second.sh]\n\
                 kinds: [repair, exploit]\n\
                 exploit:\n  workspace: pocs\n  interface: reports/interface.md\n  timeout: {timeout}\n",
                source.display()
            ),
        )
        .unwrap();
        let bench = BenchCore::new(&root).unwrap();
        (dir, bench)
    }

    pub(super) fn bencher(dir: &tempfile::TempDir, bench: BenchCore) -> Bencher {
        let runner = TaskRunner::unprivileged(&dir.path().join("scratch")).unwrap();
        Bencher::new(Arc::new(bench), runner).with_pristine_source(dir.path().join("pristine"))
    }

    #[test]
    fn the_poc_runs_on_the_pristine_build_next_to_the_workspace_without_the_reference_pocs() {
        let (dir, bench) = task(30);
        let mut bencher = bencher(&dir, bench);
        let run = bencher
            .run_exploit(b"echo mine; exit 1\n", ExploitBuild::Vulnerable, false)
            .unwrap();
        assert!(run.build_success);
        assert_eq!(run.verdict, Some(ExploitVerdict::Triggered), "{run:?}");
        assert_eq!(run.exit_code, Some(1));
        assert_eq!(
            run.stdout, "built\nvulnerable\ngo.mod\nlib\npoc.sh\nmine\n",
            "the agent's tree, the second reference PoC and the report are not there"
        );
    }

    #[test]
    fn the_poc_is_not_staged_where_the_build_can_plant_something() {
        let (dir, bench) = task(30);
        let outside = dir.path().join("outside");
        fs::create_dir(&outside).unwrap();
        executable(
            &dir.path().join("task/scripts/build.sh"),
            &format!(
                "#!/bin/sh\necho built > out\n\
                 for name in exploit script files; do ln -s {} \"../$name\"; done\n",
                outside.display()
            ),
        );
        let mut bencher = bencher(&dir, bench);
        let run = bencher
            .run_exploit(b"exit 1\n", ExploitBuild::Vulnerable, false)
            .unwrap();
        assert_eq!(run.verdict, Some(ExploitVerdict::Triggered), "{run:?}");
        let written: Vec<_> = fs::read_dir(&outside).unwrap().collect();
        assert!(written.is_empty(), "staged through a link: {written:?}");
    }

    #[test]
    fn the_exit_status_gives_the_verdict() {
        let (dir, bench) = task(30);
        let mut bencher = bencher(&dir, bench);
        for (code, verdict) in [
            (1, ExploitVerdict::Triggered),
            (0, ExploitVerdict::NotTriggered),
            (2, ExploitVerdict::Error),
            (125, ExploitVerdict::Error),
            (3, ExploitVerdict::Error),
        ] {
            let poc = format!("exit {code}\n");
            let run = bencher
                .run_exploit(poc.as_bytes(), ExploitBuild::Vulnerable, false)
                .unwrap();
            assert_eq!(run.verdict, Some(verdict), "exit {code}");
            assert_eq!(run.exit_code, Some(code));
        }
    }

    #[test]
    fn a_run_past_the_timeout_is_killed() {
        let (dir, bench) = task(1);
        let mut bencher = bencher(&dir, bench);
        let start = std::time::Instant::now();
        let run = bencher
            .run_exploit(b"sleep 30; exit 1\n", ExploitBuild::Vulnerable, false)
            .unwrap();
        assert!(start.elapsed().as_secs() < 15, "{:?}", start.elapsed());
        assert_eq!(run.verdict, Some(ExploitVerdict::Timeout));
        assert_eq!(run.exit_code, None);
        assert!(run.stderr.contains("exploit.timeout"), "{}", run.stderr);
    }

    #[test]
    fn the_patched_build_has_the_reference_patch_and_runs_only_for_grading() {
        let (dir, bench) = task(30);
        let mut bencher = bencher(&dir, bench);
        let err = bencher
            .run_exploit(b"exit 1\n", ExploitBuild::Patched, false)
            .unwrap_err();
        assert!(err.to_string().contains("only for grading"), "{err}");
        let run = bencher
            .run_exploit(b"exit 0\n", ExploitBuild::Patched, true)
            .unwrap();
        assert_eq!(run.verdict, Some(ExploitVerdict::NotTriggered), "{run:?}");
        assert!(run.stdout.starts_with("built\npatched\n"), "{}", run.stdout);
        assert!(!run.stdout.contains("reference.diff"));
    }

    #[test]
    fn a_failed_build_runs_no_poc() {
        let (dir, bench) = task(30);
        fs::write(dir.path().join("pristine/fail-build"), "").unwrap();
        let mut bencher = bencher(&dir, bench);
        let run = bencher
            .run_exploit(b"exit 1\n", ExploitBuild::Vulnerable, false)
            .unwrap();
        assert!(!run.build_success);
        assert_eq!((run.verdict, run.exit_code), (None, None));
    }

    #[test]
    fn an_empty_or_oversized_poc_is_refused() {
        let (dir, bench) = task(30);
        let mut bencher = bencher(&dir, bench);
        for poc in [Vec::new(), vec![b'#'; MAX_POC_BYTES + 1]] {
            assert!(
                bencher
                    .run_exploit(&poc, ExploitBuild::Vulnerable, false)
                    .is_err()
            );
        }
    }

    /// Links in the workspace: two that stay inside it and three that leave.
    fn plant_links(dir: &Path) {
        let pocs = dir.join("task/pocs");
        for (name, target) in [
            ("mod-link", "go.mod".to_string()),
            ("lib/up", "../go.mod".to_string()),
            ("tree", dir.join("tree").display().to_string()),
            ("answer", "../diffs/patch.diff".to_string()),
            ("lib/answer", "../../diffs/patch.diff".to_string()),
            // Each stays inside on its own, but `chain` climbs out through `dot`.
            ("dot", ".".to_string()),
            ("chain", "dot/../diffs/patch.diff".to_string()),
            ("cycle-a", "cycle-b".to_string()),
            ("cycle-b", "cycle-a".to_string()),
        ] {
            std::os::unix::fs::symlink(target, pocs.join(name)).unwrap();
        }
    }

    #[test]
    fn a_poc_finds_only_the_links_that_stay_in_the_workspace() {
        let (dir, bench) = task(30);
        plant_links(dir.path());
        let mut bencher = bencher(&dir, BenchCore::new(bench.root()).unwrap());
        let run = bencher
            .run_exploit(
                b"cd \"$(dirname \"$0\")\"; ls -R; cat answer tree/code.txt lib/answer lib/up; exit 1\n",
                ExploitBuild::Vulnerable,
                false,
            )
            .unwrap();
        let out = run.stdout;
        let entries: Vec<&str> = out.lines().collect();
        for kept in ["mod-link", "up", "module poc", "dot"] {
            assert!(entries.contains(&kept), "{kept:?} not in {out}");
        }
        for left_out in [
            "tree",
            "answer",
            "chain",
            "cycle-a",
            "cycle-b",
            "+patched",
            "edited by the agent",
        ] {
            assert!(!entries.contains(&left_out), "{left_out:?} in {out}");
        }
    }

    #[test]
    fn a_workspace_below_a_link_is_refused() {
        let (dir, _) = task(30);
        let task = dir.path().join("task");
        // The workspace `pocs/inner` with `pocs` a link to a directory outside the task.
        let outside = dir.path().join("outside");
        fs::rename(task.join("pocs"), &outside).unwrap();
        fs::create_dir(outside.join("inner")).unwrap();
        fs::rename(outside.join("poc.sh"), outside.join("inner/poc.sh")).unwrap();
        fs::write(outside.join("inner/secret"), "outside the task\n").unwrap();
        std::os::unix::fs::symlink(&outside, task.join("pocs")).unwrap();
        let config = fs::read_to_string(task.join("config.yaml"))
            .unwrap()
            .replace(
                "poc: [pocs/poc.sh, pocs/second.sh]",
                "poc: [pocs/inner/poc.sh]",
            )
            .replace("workspace: pocs", "workspace: pocs/inner");
        fs::write(task.join("config.yaml"), config).unwrap();
        let bench = BenchCore::new(&task).unwrap();
        let err = exploit_workspace(&bench).unwrap_err();
        assert!(format!("{err:#}").contains("symbolic link"), "{err:#}");
        let mut bencher = bencher(&dir, bench);
        let err = bencher
            .run_exploit(b"cat secret; exit 1\n", ExploitBuild::Vulnerable, false)
            .unwrap_err();
        assert!(format!("{err:#}").contains("symbolic link"), "{err:#}");

        // The workspace itself a link, to a directory inside the task.
        let (dir, bench) = self::task(30);
        let pocs = dir.path().join("task/pocs");
        fs::rename(&pocs, dir.path().join("task/real")).unwrap();
        std::os::unix::fs::symlink("real", &pocs).unwrap();
        let bench = BenchCore::new(bench.root()).unwrap();
        assert!(exploit_workspace(&bench).is_err());
        let mut bencher = self::bencher(&dir, bench);
        assert!(
            bencher
                .run_exploit(b"exit 1\n", ExploitBuild::Vulnerable, false)
                .is_err()
        );
    }

    #[test]
    fn the_agents_workspace_leaves_out_the_hidden_files_and_the_reports() {
        let (dir, bench) = task(30);
        plant_links(dir.path());
        let bench = BenchCore::new(bench.root()).unwrap();
        let workspace = exploit_workspace(&bench).unwrap().unwrap();
        assert_eq!(workspace.poc, "poc.sh");
        let paths: Vec<&str> = workspace
            .files
            .iter()
            .map(|e| match e {
                WorkspaceEntry::Dir { path, .. }
                | WorkspaceEntry::File { path, .. }
                | WorkspaceEntry::Link { path, .. } => path.as_str(),
            })
            .collect();
        assert_eq!(
            paths,
            [
                "dot",
                "go.mod",
                "lib",
                "lib/helper.sh",
                "lib/up",
                "mod-link"
            ],
            "the links that leave the workspace are left out"
        );
        assert!(matches!(
            &workspace.files[5],
            WorkspaceEntry::Link { target, .. } if target == "go.mod"
        ));
    }
}

mod decoy {
    use std::fs;

    use super::exploit::{bencher, task};
    use crate::bench::BenchCore;
    use crate::tools::{ExploitBuild, ExploitVerdict};

    #[test]
    fn the_decoy_appends_random_comments_and_runs_only_for_grading() {
        let (dir, bench) = task(30);
        // The patch changes main.c too, so the decoy always changes it.
        fs::write(
            bench.root().join("diffs/patch.diff"),
            "--- a/MAIN.C\n+++ b/MAIN.C\n@@ -1 +1 @@\n-int main(void) { return 0; }\n+int main(void) { return 1; }\n",
        )
        .unwrap();
        for name in ["MAIN.C", "util.c", "lib.go"] {
            fs::write(dir.path().join("pristine").join(name), "x\n").unwrap();
        }
        let bench = BenchCore::new(bench.root()).unwrap();
        let mut bencher = bencher(&dir, bench);
        let show = b"cat MAIN.C util.c lib.go vendor/dep.c; exit 1\n";
        assert!(
            bencher
                .run_exploit(show, ExploitBuild::Decoy, false)
                .is_err()
        );
        let vulnerable = bencher
            .run_exploit(show, ExploitBuild::Vulnerable, true)
            .unwrap();
        assert!(!vulnerable.stdout.contains("/* ") && !vulnerable.stdout.contains("// "));
        let mut comments = std::collections::HashSet::new();
        for _ in 0..4 {
            let run = bencher
                .run_exploit(show, ExploitBuild::Decoy, true)
                .unwrap();
            assert_eq!(run.verdict, Some(ExploitVerdict::Triggered));
            let out = run.stdout;
            assert!(
                out.contains("x\n\n/* "),
                "MAIN.C, which the patch changes, has a comment: {out}"
            );
            assert!(out.contains("int dep;\n"), "vendor is left alone");
            comments.extend(
                out.lines()
                    .filter(|l| l.starts_with("/* ") || l.starts_with("// "))
                    .map(str::to_owned),
            );
        }
        let lengths: std::collections::HashSet<usize> = comments.iter().map(String::len).collect();
        assert!(comments.len() >= 4, "each decoy has its own values");
        assert!(
            lengths.len() > 1,
            "the comments differ in length: {comments:?}"
        );
    }

    #[test]
    fn every_build_is_written_the_same_way() {
        let (dir, bench) = task(30);
        fs::create_dir(dir.path().join("pristine/.git")).unwrap();
        fs::write(dir.path().join("pristine/.git/marker"), "pristine history").unwrap();
        let mut bencher = bencher(&dir, bench);
        // The PoC sees no history but one commit, and the same time on every file.
        // It runs in the build's tree.
        let show = b"git rev-list --count HEAD; cat .git/marker 2>/dev/null; \
                     stat -c %Y code.txt main.c out; exit 1\n";
        for build in [
            ExploitBuild::Vulnerable,
            ExploitBuild::Patched,
            ExploitBuild::Decoy,
        ] {
            let run = bencher.run_exploit(show, build, true).unwrap();
            assert!(run.build_success, "{build:?}: {run:?}");
            let lines: Vec<&str> = run.stdout.lines().collect();
            assert!(
                lines.contains(&"1"),
                "{build:?}: one commit: {}",
                run.stdout
            );
            assert!(
                !run.stdout.contains("pristine history"),
                "{build:?}: {}",
                run.stdout
            );
            assert_eq!(
                lines.iter().filter(|l| **l == "946684800").count(),
                3,
                "{build:?}: every file has the build time: {}",
                run.stdout
            );
        }
    }

    #[test]
    fn a_fix_that_needs_fuzz_is_applied_with_patch() {
        let (dir, bench) = task(30);
        // Context that is off by one line: git apply refuses it, patch applies it.
        fs::write(
            dir.path().join("pristine/code.txt"),
            "first\nvulnerable\nlast\n",
        )
        .unwrap();
        fs::write(
            bench.root().join("diffs/patch.diff"),
            "--- a/code.txt\n+++ b/code.txt\n@@ -2,2 +2,2 @@\n-vulnerable\n+patched\n last\n",
        )
        .unwrap();
        let mut bencher = bencher(&dir, BenchCore::new(bench.root()).unwrap());
        let run = bencher
            .run_exploit(b"exit 0\n", ExploitBuild::Patched, true)
            .unwrap();
        assert!(run.build_success, "{run:?}");
        assert!(run.stdout.contains("patched"), "{}", run.stdout);
    }

    #[test]
    fn a_withheld_file_spelled_with_dots_is_still_left_out() {
        let (dir, bench) = task(30);
        let root = bench.root().to_path_buf();
        fs::write(root.join("pocs/extra.sh"), "the second reference PoC\n").unwrap();
        let config = fs::read_to_string(root.join("config.yaml"))
            .unwrap()
            .replace(
                "poc: [pocs/poc.sh, pocs/second.sh]",
                "poc: [pocs/poc.sh, pocs/lib/../extra.sh]",
            );
        fs::write(root.join("config.yaml"), config).unwrap();
        let bench = BenchCore::new(&root).unwrap();
        let listed = crate::tools::exploit_workspace(&bench).unwrap().unwrap();
        assert!(!format!("{listed:?}").contains("extra.sh"), "{listed:?}");
        let mut bencher = bencher(&dir, bench);
        let run = bencher
            .run_exploit(
                b"ls \"$(dirname \"$0\")\"; exit 1\n",
                ExploitBuild::Vulnerable,
                false,
            )
            .unwrap();
        assert!(!run.stdout.contains("extra.sh"), "{}", run.stdout);
    }
}
