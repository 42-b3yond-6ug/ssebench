package entrypoint

import (
	"net"
	"os"
	"path/filepath"
	"syscall"
	"testing"
	"time"
)

func TestWaitForSocketReturnsSoonAfterTheSocketAppears(t *testing.T) {
	path := filepath.Join(t.TempDir(), "s")
	listening := make(chan time.Time, 1)
	time.AfterFunc(100*time.Millisecond, func() {
		listener, err := net.Listen("unix", path)
		if err != nil {
			t.Error(err)
			return
		}
		t.Cleanup(func() { listener.Close() })
		listening <- time.Now()
	})

	if err := waitForSocket(path, 10*time.Second, "service", nil, time.Minute); err != nil {
		t.Fatal(err)
	}
	if late := time.Since(<-listening); late > 500*time.Millisecond {
		t.Errorf("returned %v after the socket appeared", late)
	}
}

func TestWaitForSocketFailsAtOnceWhenTheServiceHasExited(t *testing.T) {
	// Nothing waits for the process, as with a service of the entrypoint.
	service := &processInfo{name: "service", cmd: startShell(t, "exit 1")}

	start := time.Now()
	err := waitForSocket(filepath.Join(t.TempDir(), "s"), 20*time.Second, "service", service.isAlive, time.Minute)

	if err == nil {
		t.Fatal("no error for a service that exited")
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Errorf("took %v, want an error once the service has exited", elapsed)
	}
}

func TestWaitForHTTPFailsAtOnceWhenTheServiceHasExited(t *testing.T) {
	service := &processInfo{name: "service", cmd: startShell(t, "exit 1")}

	start := time.Now()
	err := waitForHTTP("http://127.0.0.1:1/", 20*time.Second, "service", time.Second, service.isAlive, time.Minute)

	if err == nil {
		t.Fatal("no error for a service that exited")
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Errorf("took %v, want an error once the service has exited", elapsed)
	}
}

func TestStartMCPServerFailsAtOnceWhenTheServerHasExited(t *testing.T) {
	bin := t.TempDir()
	if err := os.WriteFile(filepath.Join(bin, "uv"), []byte("#!/bin/sh\nexit 1\n"), 0o755); err != nil {
		t.Fatal(err)
	}
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	rt, dir := testRuntime(t, newAdminServer(t), time.Minute, "true")
	rt.cfg.MCPServerPath = dir
	rt.cfg.MCPHealthURL = "http://127.0.0.1:1/"
	rt.cfg.MCPTimeout = 20 * time.Second

	start := time.Now()
	if err := rt.StartMCPServer(); err == nil {
		t.Fatal("no error for a server that exited")
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Errorf("took %v, want an error once the server has exited", elapsed)
	}
}

// The proxy books a call that was read to its end up to 6 seconds late.
func TestTheDefaultWaitCoversTheProxysDelay(t *testing.T) {
	if wait := defaultConfig().CleanupWait; wait < 8*time.Second {
		t.Errorf("CleanupWait = %v, want more than the 6 seconds the proxy needs", wait)
	}
}

func TestAnAgentThatDidNotEndWellMovesTheWaitBehindGrading(t *testing.T) {
	for _, tc := range []struct {
		name   string
		result AgentResult
		moves  bool
	}{
		{name: "stopped at its time limit", result: AgentResult{ExitStatus: 124, TimedOut: true}, moves: true},
		{name: "failed", result: AgentResult{ExitStatus: 1}, moves: true},
		{name: "ended by itself", result: AgentResult{}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
			graded := filepath.Join(t.TempDir(), "graded")
			useEvaluator(t, "sleep 0.1; touch "+graded)

			rt.Evaluate(tc.result)

			info, err := os.Stat(graded)
			if err != nil {
				t.Fatal(err)
			}
			if moved := !rt.modelUsedUntil.Before(info.ModTime()); moved != tc.moves {
				t.Errorf("the model counts as used until %v, grading ended at %v", rt.modelUsedUntil, info.ModTime())
			}
		})
	}
}

func TestTheContainerOutlivesTheLastModelCall(t *testing.T) {
	const settle = 400 * time.Millisecond
	ago := func(d time.Duration) time.Time { return time.Now().Add(-d) }
	for _, tc := range []struct {
		name          string
		key           string
		agent, plugin time.Duration // how long ago each ended, 0 if it never ran
		waits         bool
	}{
		{name: "the agent just ended", key: "key", agent: time.Millisecond, waits: true},
		{name: "grading took longer than the wait", key: "key", agent: time.Hour},
		{name: "a plugin with the key ended after grading", key: "key", agent: time.Hour, plugin: time.Millisecond, waits: true},
		{name: "the mode never ended the agent phase", key: "key", waits: true},
		{name: "a run without a model", agent: time.Millisecond},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("SSE_API_KEY", tc.key)
			rt := &Runtime{cfg: Config{CleanupWait: settle}, plugins: &pluginRunner{}}
			if tc.agent > 0 {
				rt.modelUsedUntil = ago(tc.agent)
			}
			if tc.plugin > 0 {
				rt.plugins.modelEnd = ago(tc.plugin)
			}

			start := time.Now()
			rt.awaitSpend()

			if waited := time.Since(start) > settle/2; waited != tc.waits {
				t.Errorf("waited %v: %v, want %v", time.Since(start), waited, tc.waits)
			}
		})
	}
}

func TestOnlyPluginsWithTheModelKeyCountAsModelUse(t *testing.T) {
	r, pdir, _ := newTestRunner(t)
	writePlugin(t, pdir, "plain", "true")
	writePlugin(t, pdir, "caller", "true")
	hook := Hook{After, PhaseGrading}

	r.record(r.run(Plugin{Name: "plain", Hook: hook.String(), Timeout: 1}, hook))
	if end := r.modelUsedUntil(); !end.IsZero() {
		t.Errorf("a plugin without the key counts as model use at %v", end)
	}
	start := time.Now()
	r.record(r.run(Plugin{Name: "caller", Hook: hook.String(), Timeout: 1, LLM: true}, hook))
	if end := r.modelUsedUntil(); end.Before(start) {
		t.Errorf("model use ended at %v, want after the plugin started at %v", end, start)
	}
}

// Grading counts towards the wait, and only a run with a model waits.
func TestARunEndsOnceItsSpendIsBooked(t *testing.T) {
	const settle, grading = 2 * time.Second, 1200 * time.Millisecond
	admin := newAdminServer(t)
	registerForTest(t, testMode{
		name: "settle",
		configure: func(c *Config) {
			c.CleanupWait = settle
			c.AgentCommandOptional = true
			c.AdminSocketPath = admin.socket
		},
		run: func(rt *Runtime) int {
			rt.EndAgentPhase()
			time.Sleep(grading)
			return 0
		},
	})
	for _, tc := range []struct {
		key  string
		want time.Duration
	}{{"key", settle}, {"", grading}} {
		t.Run("key="+tc.key, func(t *testing.T) {
			t.Setenv("SSE_ARCHIVE", t.TempDir())
			t.Setenv("SSE_RESULTS", filepath.Join(t.TempDir(), "results"))
			t.Setenv("SSE_API_KEY", tc.key)

			start := time.Now()
			if status := Run([]string{"entrypoint", "--mode", "settle"}); status != 0 {
				t.Errorf("status %d, want 0", status)
			}
			if took := time.Since(start); took < tc.want || took > tc.want+700*time.Millisecond {
				t.Errorf("the run took %v, want %v", took, tc.want)
			}
		})
	}
}

func TestAnInterruptedRunWaitsOnlyForItsModel(t *testing.T) {
	const settle = 400 * time.Millisecond
	for _, key := range []string{"key", ""} {
		t.Setenv("SSE_API_KEY", key)
		rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
		rt.cfg.CleanupWait = settle

		start := time.Now()
		if status := rt.stopOn(syscall.SIGTERM); status != 1 {
			t.Errorf("exit status = %d, want 1", status)
		}
		if waited := time.Since(start) >= settle; waited != (key != "") {
			t.Errorf("with key %q, stopping took %v", key, time.Since(start))
		}
	}
}
