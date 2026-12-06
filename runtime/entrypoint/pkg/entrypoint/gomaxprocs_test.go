package entrypoint

import (
	"os"
	"path/filepath"
	"testing"
)

// fakeCgroup points the entrypoint at a cgroup tree of the given files and
// the given /proc/self/cgroup content ("" for none).
func fakeCgroup(t *testing.T, files map[string]string, self string) {
	t.Helper()
	root := t.TempDir()
	for name, content := range files {
		file := filepath.Join(root, name)
		if err := os.MkdirAll(filepath.Dir(file), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(file, []byte(content), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	proc := filepath.Join(t.TempDir(), "cgroup")
	if self != "" {
		if err := os.WriteFile(proc, []byte(self), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	savedRoot, savedProc := cgroupRoot, procSelfCgroup
	cgroupRoot, procSelfCgroup = root, proc
	t.Cleanup(func() { cgroupRoot, procSelfCgroup = savedRoot, savedProc })
}

// unsetGOMAXPROCS clears GOMAXPROCS for the test and restores it afterwards.
func unsetGOMAXPROCS(t *testing.T) {
	t.Helper()
	t.Setenv(gomaxprocsEnv, "")
	if err := os.Unsetenv(gomaxprocsEnv); err != nil {
		t.Fatal(err)
	}
}

func TestGomaxprocsIsTheLimitRoundedDownWithinTheCPUs(t *testing.T) {
	for _, tc := range []struct {
		limit float64
		cpus  int
		want  int
	}{
		{4, 256, 4},
		{2.5, 256, 2},
		{0.5, 256, 1},
		{0.01, 256, 1},
		{16, 8, 8},
		{8, 8, 8},
	} {
		if got := gomaxprocs(tc.limit, tc.cpus); got != tc.want {
			t.Errorf("gomaxprocs(%v, %d) = %d, want %d", tc.limit, tc.cpus, got, tc.want)
		}
	}
}

func TestCPULimit(t *testing.T) {
	for _, tc := range []struct {
		name  string
		files map[string]string
		self  string
		want  float64
		ok    bool
	}{
		{name: "v2, own namespace", files: map[string]string{"cpu.max": "400000 100000\n"}, self: "0::/\n", want: 4, ok: true},
		{name: "v2, fractional", files: map[string]string{"cpu.max": "250000 100000\n"}, self: "0::/\n", want: 2.5, ok: true},
		{name: "v2, no limit", files: map[string]string{"cpu.max": "max 100000\n"}, self: "0::/\n"},
		{name: "v2, without /proc/self/cgroup", files: map[string]string{"cpu.max": "200000 100000\n"}, want: 2, ok: true},
		{
			// The host's hierarchy: the pod's cgroup caps the container's.
			name: "v2, host namespace, parent lower",
			files: map[string]string{
				"kubepods/pod1/cpu.max":     "300000 100000\n",
				"kubepods/pod1/ctr/cpu.max": "800000 100000\n",
				"kubepods/cpu.max":          "max 100000\n",
			},
			self: "0::/kubepods/pod1/ctr\n",
			want: 3, ok: true,
		},
		{
			name:  "v2, host namespace, own limit",
			files: map[string]string{"system.slice/docker-1.scope/cpu.max": "600000 100000\n"},
			self:  "0::/system.slice/docker-1.scope\n",
			want:  6, ok: true,
		},
		{
			name:  "v1",
			files: map[string]string{"cpu,cpuacct/cpu.cfs_quota_us": "150000\n", "cpu,cpuacct/cpu.cfs_period_us": "100000\n"},
			self:  "4:cpu,cpuacct:/docker/1\n",
			want:  1.5, ok: true,
		},
		{
			name:  "v1, no limit",
			files: map[string]string{"cpu/cpu.cfs_quota_us": "-1\n", "cpu/cpu.cfs_period_us": "100000\n"},
			self:  "4:cpu,cpuacct:/docker/1\n",
		},
		{name: "no cgroup files"},
		{name: "malformed", files: map[string]string{"cpu.max": "lots\n"}, self: "0::/\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fakeCgroup(t, tc.files, tc.self)
			got, ok := cpuLimit()
			if got != tc.want || ok != tc.ok {
				t.Errorf("cpuLimit() = %v, %v, want %v, %v", got, ok, tc.want, tc.ok)
			}
		})
	}
}

func TestSetGOMAXPROCSKeepsAValueTheContainerWasGiven(t *testing.T) {
	fakeCgroup(t, map[string]string{"cpu.max": "100000 100000\n"}, "0::/\n")
	t.Setenv(gomaxprocsEnv, "7")
	setGOMAXPROCS()
	if got := os.Getenv(gomaxprocsEnv); got != "7" {
		t.Errorf("GOMAXPROCS = %q, want the given 7", got)
	}
}

func TestSetGOMAXPROCSLeavesItUnsetWithoutALimit(t *testing.T) {
	fakeCgroup(t, map[string]string{"cpu.max": "max 100000\n"}, "0::/\n")
	unsetGOMAXPROCS(t)
	setGOMAXPROCS()
	if got, ok := os.LookupEnv(gomaxprocsEnv); ok {
		t.Errorf("GOMAXPROCS = %q, want it unset", got)
	}
}

// Every process the entrypoint starts gets GOMAXPROCS: a service such as the
// daemon (which passes its environment on to the runner's scripts), the agent
// and a login shell it starts, and the evaluator.
func TestGOMAXPROCSReachesEveryProcessTheEntrypointStarts(t *testing.T) {
	fakeCgroup(t, map[string]string{"cpu.max": "100000 100000\n"}, "0::/\n")
	unsetGOMAXPROCS(t)
	const want = "1"

	dir := t.TempDir()
	admin := newAdminServer(t, filepath.Join(dir, "graded"))
	t.Setenv("SSE_ARCHIVE", filepath.Join(dir, "archive"))
	t.Setenv("SSE_RESULTS", filepath.Join(dir, "results"))
	useEvaluator(t, "env > "+filepath.Join(dir, "evaluator.env"))
	registerForTest(t, testMode{
		name: "gomaxprocs",
		configure: func(c *Config) {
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

	agent := "env > " + filepath.Join(dir, "agent.env") + "; bash -l -c env > " + filepath.Join(dir, "login.env")
	_ = Run([]string{"entrypoint", "--mode", "gomaxprocs", "--", agent})

	for _, name := range []string{"service.env", "agent.env", "login.env", "evaluator.env"} {
		if got := readEnv(t, filepath.Join(dir, name))[gomaxprocsEnv]; got != want {
			t.Errorf("%s has GOMAXPROCS=%q, want %q", name, got, want)
		}
	}
}
