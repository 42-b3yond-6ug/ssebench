package entrypoint

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type ungraded struct {
	Patch *struct {
		Status   string `json:"status"`
		ErrorMsg string `json:"error_msg"`
	} `json:"patch_result"`
	Exploit *struct{} `json:"exploit_result"`
	Runtime struct {
		Duration int            `json:"agent_duration"`
		TimedOut bool           `json:"agent_timeout"`
		ExitCode int            `json:"agent_exit_code"`
		Failure  gradingFailure `json:"grading_failure"`
	} `json:"runtime_result"`
}

func readUngraded(t *testing.T, rt *Runtime) ungraded {
	t.Helper()
	content, err := os.ReadFile(filepath.Join(rt.cfg.ResultsPath, "result.json"))
	if err != nil {
		t.Fatal(err)
	}
	var got ungraded
	if err := json.Unmarshal(content, &got); err != nil {
		t.Fatalf("%s: %v", content, err)
	}
	return got
}

func useMemoryEvents(t *testing.T) string {
	t.Helper()
	saved := memoryEventsFile
	memoryEventsFile = filepath.Join(t.TempDir(), "memory.events")
	t.Cleanup(func() { memoryEventsFile = saved })
	if err := os.WriteFile(memoryEventsFile, []byte("low 0\noom 3\noom_kill 1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	return memoryEventsFile
}

func TestARunWhoseEvaluatorDiesIsRecordedAsUngraded(t *testing.T) {
	events := useMemoryEvents(t)
	for name, tc := range map[string]struct {
		script string
		byRun  bool
		words  string
	}{
		"killed":              {"kill -9 $$", false, "ended without a grade: signal: killed"},
		"ends without a word": {"true", false, "ended without a grade"},
		"used up the memory":  {"printf 'oom 4\\noom_kill 2\\n' > " + events + "; kill -9 $$", true, "want of memory"},
		"killed for others":   {"printf 'oom 3\\noom_kill 2\\n' > " + events + "; kill -9 $$", false, "want of memory"},
	} {
		t.Run(name, func(t *testing.T) {
			rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
			useEvaluator(t, tc.script)
			if err := os.WriteFile(events, []byte("oom 3\noom_kill 1\n"), 0o644); err != nil {
				t.Fatal(err)
			}

			rt.Evaluate(AgentResult{ExitStatus: 3, Duration: 7 * time.Second, TimedOut: true})

			got := readUngraded(t, rt)
			if got.Patch == nil || got.Patch.Status != "error" || !strings.Contains(got.Patch.ErrorMsg, tc.words) {
				t.Errorf("patch_result = %+v, want an error with %q", got.Patch, tc.words)
			}
			if got.Runtime.ExitCode != 3 || got.Runtime.Duration != 7 || !got.Runtime.TimedOut {
				t.Errorf("runtime_result = %+v, want how the agent ended", got.Runtime)
			}
			if want := (gradingFailure{Step: "grading", ByRun: tc.byRun}); got.Runtime.Failure != want {
				t.Errorf("grading_failure = %+v, want %+v", got.Runtime.Failure, want)
			}
		})
	}
}

func TestTheEvaluatorsGradeIsLeftAlone(t *testing.T) {
	rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
	path := filepath.Join(rt.cfg.ResultsPath, "result.json")
	useEvaluator(t, "echo graded > "+path+"; kill -9 $$")

	rt.Evaluate(AgentResult{})

	if content, _ := os.ReadFile(path); string(content) != "graded\n" {
		t.Errorf("result.json = %q, want the evaluator's", content)
	}
}

func TestAnUngradedRunHasTheGradeObjectOfItsKind(t *testing.T) {
	t.Setenv("SSE_TASK_KIND", "exploit")
	rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
	rt.phaseErr = errors.New("a process is still there")
	useSave(t, "true")

	rt.Evaluate(AgentResult{})

	if got := readUngraded(t, rt); got.Exploit == nil || got.Patch != nil {
		t.Errorf("result.json has the wrong grade object: %+v", got)
	}
}

// The patch is saved for a fresh container to grade. Only when there is nothing
// to save for the agent's own doing, or the run used up its memory, is the run
// the reason that it has no grade.
func TestARunWhosePhaseDoesNotEndIsSavedAndNotGraded(t *testing.T) {
	events := useMemoryEvents(t)
	savedTimeout := agentExitedTimeout
	t.Cleanup(func() { agentExitedTimeout = savedTimeout })
	gone := &adminServer{socket: filepath.Join(t.TempDir(), "gone")}

	for name, tc := range map[string]struct {
		admin   *adminServer
		timeout time.Duration
		save    string
		events  string
		byRun   bool
	}{
		"the daemon takes too long":     {newAdminServer(t), time.Nanosecond, "true", "oom_kill 0\n", false},
		"the agent left nothing":        {newAdminServer(t), time.Nanosecond, "exit 3", "oom_kill 0\n", true},
		"the daemon is gone":            {gone, savedTimeout, "exit 1", "oom_kill 0\n", false},
		"the run used up the memory":    {gone, savedTimeout, "exit 1", "oom 1\noom_kill 1\n", true},
		"the machine ran out of memory": {gone, savedTimeout, "exit 1", "oom 0\noom_kill 1\n", false},
	} {
		t.Run(name, func(t *testing.T) {
			if err := os.WriteFile(events, []byte(tc.events), 0o644); err != nil {
				t.Fatal(err)
			}
			agentExitedTimeout = tc.timeout
			rt, _ := testRuntime(t, tc.admin, time.Minute, "true")
			dir := t.TempDir()
			graded, env := filepath.Join(dir, "graded"), filepath.Join(dir, "env")
			useEvaluator(t, "touch "+graded)
			useSave(t, "env > "+env+"; "+tc.save)

			rt.Evaluate(AgentResult{})

			if _, err := os.Stat(graded); !os.IsNotExist(err) {
				t.Fatalf("the run was graded: %v", err)
			}
			if got := readEnv(t, env)["SSE_DAEMON_SOCKET"]; got != tc.admin.socket {
				t.Errorf("SSE_DAEMON_SOCKET = %q, want the admin socket", got)
			}
			got := readUngraded(t, rt).Runtime.Failure
			if want := (gradingFailure{Step: "agent_phase_end", ByRun: tc.byRun}); got != want {
				t.Errorf("grading_failure = %+v, want %+v", got, want)
			}
		})
	}
}

// A process can need longer than the entrypoint waits, for example for a slow
// disk. The daemon waits for it too.
func TestAProcessThatEndsLateDoesNotKeepARunFromItsGrade(t *testing.T) {
	saved := stopAgentProcesses
	t.Cleanup(func() { stopAgentProcesses = saved })
	stuck := errors.New("survived: [7]")
	useSave(t, "true")

	for name, tc := range map[string]struct {
		stops  []error
		graded bool
	}{
		"it is gone after the daemon": {[]error{stuck, nil}, true},
		"it is still there":           {[]error{stuck, stuck}, false},
	} {
		t.Run(name, func(t *testing.T) {
			calls := 0
			stopAgentProcesses = func() error { calls++; return tc.stops[calls-1] }
			rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
			graded := filepath.Join(t.TempDir(), "graded")
			useEvaluator(t, "touch "+graded)

			rt.Evaluate(AgentResult{})

			if _, err := os.Stat(graded); (err == nil) != tc.graded {
				t.Errorf("graded: %v, want %v", err, tc.graded)
			}
			if calls != 2 {
				t.Errorf("stopped the processes %d times, want 2", calls)
			}
		})
	}
}
