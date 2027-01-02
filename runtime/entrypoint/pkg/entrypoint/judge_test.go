package entrypoint

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

const judgeSettings = `{"model":"m","key":"sk-judge","budget":0.5,"base_url":"http://proxy"}`

func writeJudgeSettings(t *testing.T, results string) {
	t.Helper()
	if err := os.MkdirAll(results, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(results, JudgeSettingsFile), []byte(judgeSettings), 0o600); err != nil {
		t.Fatal(err)
	}
}

func TestStashJudgeMovesTheSettingsOutOfTheResultsDirectory(t *testing.T) {
	results := t.TempDir()
	path := filepath.Join(t.TempDir(), "run", "judge.json")
	writeJudgeSettings(t, results)

	given, err := stashJudge(results, path)
	if err != nil || !given {
		t.Fatalf("stashJudge = %v, %v", given, err)
	}
	if _, err := os.Stat(filepath.Join(results, JudgeSettingsFile)); !os.IsNotExist(err) {
		t.Errorf("the settings are still in the results directory: %v", err)
	}
	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Mode().Perm() != 0o600 {
		t.Errorf("mode %v, want 0600", info.Mode().Perm())
	}
	if dir, _ := os.Stat(filepath.Dir(path)); dir.Mode().Perm() != 0o700 {
		t.Errorf("a new directory gets mode %v, want 0700", dir.Mode().Perm())
	}
	if data, _ := os.ReadFile(path); string(data) != judgeSettings {
		t.Errorf("stored %q", data)
	}
}

func TestStashJudgeWithoutAJudge(t *testing.T) {
	path := filepath.Join(t.TempDir(), "judge.json")
	given, err := stashJudge(t.TempDir(), path)
	if err != nil || given {
		t.Fatalf("stashJudge = %v, %v", given, err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Errorf("a file was written without a judge: %v", err)
	}
}

func TestStashJudgeRefusesLinks(t *testing.T) {
	dir := t.TempDir()
	results := filepath.Join(dir, "results")
	writeJudgeSettings(t, results)
	target := filepath.Join(dir, "elsewhere")
	path := filepath.Join(dir, "judge.json")
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	if _, err := stashJudge(results, path); err == nil {
		t.Fatal("stashJudge wrote through a symbolic link")
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Error("the link's target was created")
	}
	if _, err := os.Stat(filepath.Join(results, JudgeSettingsFile)); !os.IsNotExist(err) {
		t.Error("the settings stayed in the results directory after a failure")
	}

	linked := filepath.Join(dir, "linked")
	if err := os.MkdirAll(linked, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(filepath.Join(results, "nothing"), filepath.Join(linked, JudgeSettingsFile)); err != nil {
		t.Fatal(err)
	}
	if given, err := stashJudge(linked, filepath.Join(dir, "other.json")); err == nil || given {
		t.Errorf("a linked settings file was read: %v, %v", given, err)
	}
}

func TestOnlyTheEvaluatorLearnsWhereTheJudgeIs(t *testing.T) {
	dir := t.TempDir()
	judgePath := filepath.Join(dir, "run", "judge.json")
	results := filepath.Join(dir, "results")
	writeJudgeSettings(t, results)
	admin := newAdminServer(t, filepath.Join(dir, "graded"))
	t.Setenv("SSE_ARCHIVE", filepath.Join(dir, "archive"))
	t.Setenv("SSE_RESULTS", results)
	useEvaluator(t, "env > "+filepath.Join(dir, "evaluator.env")+"; cat \"$SSE_JUDGE_FILE\" > "+filepath.Join(dir, "seen"))
	registerForTest(t, testMode{
		name: "judge-check",
		configure: func(c *Config) {
			c.JudgePath = judgePath
			c.EvaluatorPath = dir
			c.AdminSocketPath = admin.socket
			c.CleanupWait = 0
		},
		run: func(rt *Runtime) int {
			if err := rt.StartService("svc", []string{"/bin/sh", "-c", "env > " + filepath.Join(dir, "service.env")}, "", nil); err != nil {
				t.Error(err)
			}
			result, err := rt.RunAgent()
			if err != nil {
				t.Error(err)
			}
			rt.Evaluate(result)
			return 0
		},
	})

	_ = Run([]string{"entrypoint", "--mode", "judge-check", "--", "env > " + filepath.Join(dir, "agent.env")})

	for _, name := range []string{"service.env", "agent.env"} {
		env := readEnv(t, filepath.Join(dir, name))
		if _, ok := env[JudgeFileEnv]; ok {
			t.Errorf("%s has %s", name, JudgeFileEnv)
		}
	}
	env := readEnv(t, filepath.Join(dir, "evaluator.env"))
	if env[JudgeFileEnv] != judgePath {
		t.Errorf("the evaluator got %s=%q, want %q", JudgeFileEnv, env[JudgeFileEnv], judgePath)
	}
	if seen, _ := os.ReadFile(filepath.Join(dir, "seen")); string(seen) != judgeSettings {
		t.Errorf("the evaluator read %q", seen)
	}
	if _, err := os.Stat(judgePath); !os.IsNotExist(err) {
		t.Errorf("the judge's settings outlive grading: %v", err)
	}
}

func TestTheJudgesSettingsGoWhenTheRunEndsWithoutGrading(t *testing.T) {
	dir := t.TempDir()
	judgePath := filepath.Join(dir, "run", "judge.json")
	results := filepath.Join(dir, "results")
	writeJudgeSettings(t, results)
	t.Setenv("SSE_ARCHIVE", filepath.Join(dir, "archive"))
	t.Setenv("SSE_RESULTS", results)
	var kept error
	registerForTest(t, testMode{
		name:      "judge-no-grading",
		configure: func(c *Config) { c.JudgePath = judgePath; c.CleanupWait = 0 },
		run: func(rt *Runtime) int {
			_, kept = os.Stat(judgePath)
			return 1
		},
	})

	_ = Run([]string{"entrypoint", "--mode", "judge-no-grading", "--", "true"})

	if kept != nil {
		t.Fatalf("the settings were not kept during the run: %v", kept)
	}
	if _, err := os.Stat(judgePath); !os.IsNotExist(err) {
		t.Errorf("the judge's settings outlive a run that was never graded: %v", err)
	}
}

// A kept container never returns from the mode, which is where the other
// removal is.
func TestTheJudgesSettingsGoWhenThePhaseDoesNotEndSafely(t *testing.T) {
	dir := t.TempDir()
	judgePath := filepath.Join(dir, "judge.json")
	if err := os.WriteFile(judgePath, []byte(judgeSettings), 0o600); err != nil {
		t.Fatal(err)
	}
	graded := filepath.Join(dir, "graded")
	useEvaluator(t, "touch "+graded)
	rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
	rt.cfg.JudgePath = judgePath
	rt.hasJudge = true
	rt.phaseErr = errors.New("a process is still there")
	useSave(t, "true")

	rt.Evaluate(AgentResult{})

	if _, err := os.Stat(graded); !os.IsNotExist(err) {
		t.Fatalf("the run was graded: %v", err)
	}
	if _, err := os.Stat(judgePath); !os.IsNotExist(err) {
		t.Errorf("the judge's settings outlive a run whose agent phase did not end: %v", err)
	}
}

func TestAStopSignalRemovesTheJudgesSettings(t *testing.T) {
	judgePath := filepath.Join(t.TempDir(), "judge.json")
	if err := os.WriteFile(judgePath, []byte(judgeSettings), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg := defaultConfig()
	cfg.JudgePath = judgePath
	cfg.CleanupWait = 0
	rt := newRuntime(cfg, []string{"true"})
	rt.hasJudge = true

	_ = rt.stopOn(syscall.SIGTERM)

	if _, err := os.Stat(judgePath); !os.IsNotExist(err) {
		t.Errorf("the judge's settings outlive a stop signal: %v", err)
	}
}
