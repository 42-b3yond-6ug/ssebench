package entrypoint

import (
	"os"
	"path/filepath"
	"testing"
)

func TestStashJudgeMovesTheKeyOutOfTheEnvironment(t *testing.T) {
	path := filepath.Join(t.TempDir(), "run", "judge.json")
	t.Setenv(JudgeEnv, `{"model":"m","key":"sk-judge","budget":0.5,"base_url":"http://proxy"}`)

	given, err := stashJudge(path)
	if err != nil || !given {
		t.Fatalf("stashJudge = %v, %v", given, err)
	}
	if _, ok := os.LookupEnv(JudgeEnv); ok {
		t.Fatalf("%s is still in the environment", JudgeEnv)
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
	data, _ := os.ReadFile(path)
	if string(data) != `{"model":"m","key":"sk-judge","budget":0.5,"base_url":"http://proxy"}` {
		t.Errorf("stored %q", data)
	}
}

func TestStashJudgeWithoutAJudge(t *testing.T) {
	path := filepath.Join(t.TempDir(), "judge.json")
	t.Setenv(JudgeEnv, "")
	given, err := stashJudge(path)
	if err != nil || given {
		t.Fatalf("stashJudge = %v, %v", given, err)
	}
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Errorf("a file was written without a judge: %v", err)
	}
}

func TestStashJudgeRefusesALink(t *testing.T) {
	dir := t.TempDir()
	target := filepath.Join(dir, "elsewhere")
	path := filepath.Join(dir, "judge.json")
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
	t.Setenv(JudgeEnv, `{"key":"sk-judge"}`)
	if _, err := stashJudge(path); err == nil {
		t.Fatal("stashJudge wrote through a symbolic link")
	}
	if _, ok := os.LookupEnv(JudgeEnv); ok {
		t.Fatalf("%s is still in the environment after a failure", JudgeEnv)
	}
	if _, err := os.Stat(target); !os.IsNotExist(err) {
		t.Error("the link's target was created")
	}
}

func TestOnlyTheEvaluatorLearnsWhereTheJudgeIs(t *testing.T) {
	dir := t.TempDir()
	judgePath := filepath.Join(dir, "run", "judge.json")
	admin := newAdminServer(t, filepath.Join(dir, "graded"))
	t.Setenv("SSE_ARCHIVE", filepath.Join(dir, "archive"))
	t.Setenv("SSE_RESULTS", filepath.Join(dir, "results"))
	t.Setenv(JudgeEnv, `{"key":"sk-judge"}`)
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
		if _, ok := env[JudgeEnv]; ok {
			t.Errorf("%s has %s", name, JudgeEnv)
		}
		if _, ok := env[JudgeFileEnv]; ok {
			t.Errorf("%s has %s", name, JudgeFileEnv)
		}
	}
	env := readEnv(t, filepath.Join(dir, "evaluator.env"))
	if env[JudgeFileEnv] != judgePath {
		t.Errorf("the evaluator got %s=%q, want %q", JudgeFileEnv, env[JudgeFileEnv], judgePath)
	}
	if _, ok := env[JudgeEnv]; ok {
		t.Errorf("the evaluator got the key in %s", JudgeEnv)
	}
	if seen, _ := os.ReadFile(filepath.Join(dir, "seen")); string(seen) != `{"key":"sk-judge"}` {
		t.Errorf("the evaluator read %q", seen)
	}
	if _, err := os.Stat(judgePath); !os.IsNotExist(err) {
		t.Errorf("the judge's settings outlive grading: %v", err)
	}
}
