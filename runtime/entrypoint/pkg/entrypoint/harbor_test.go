package entrypoint

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"
)

// useHarborDirs points the harbor mode at temporary state and capture
// directories, and makes the capture run script.
func useHarborDirs(t *testing.T, script string) (state, capture string) {
	t.Helper()
	state, capture = filepath.Join(t.TempDir(), "state"), filepath.Join(t.TempDir(), "parent", "capture")
	savedState, savedCapture, savedArgv, savedPoll := harborStateDir, harborCaptureDir, captureArgv, harborPoll
	harborStateDir, harborCaptureDir = state, capture
	captureArgv = []string{"/bin/sh", "-c", script, "capture"}
	harborPoll = 10 * time.Millisecond
	t.Cleanup(func() {
		harborStateDir, harborCaptureDir, captureArgv, harborPoll = savedState, savedCapture, savedArgv, savedPoll
	})
	if err := os.MkdirAll(state, 0o700); err != nil {
		t.Fatal(err)
	}
	return state, capture
}

func TestHarborCaptureEndsTheAgentPhaseFirst(t *testing.T) {
	admin := newAdminServer(t)
	rt, _ := testRuntime(t, admin, time.Minute, "true")
	// The script gets the capture directory, and the admin socket as the daemon's.
	_, capture := useHarborDirs(t, `mkdir -p "$1" && echo "$SSE_DAEMON_SOCKET" > "$1/socket"`)

	if err := rt.harborCapture(); err != nil {
		t.Fatal(err)
	}

	if calls := admin.Calls(); !slices.Equal(calls, []string{"POST /admin/agent_exited"}) {
		t.Errorf("admin calls = %q", calls)
	}
	got, err := os.ReadFile(filepath.Join(capture, "socket"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(string(got)) != admin.socket {
		t.Errorf("the capture used socket %q, want the admin socket %q", got, admin.socket)
	}
}

func TestHarborEndsThePhaseBeforeTheCaptureIsAskedFor(t *testing.T) {
	admin := newAdminServer(t)
	rt, _ := testRuntime(t, admin, time.Minute, "true")
	useHarborDirs(t, "true")
	saved := harborPhaseDir
	harborPhaseDir = t.TempDir()
	t.Cleanup(func() { harborPhaseDir = saved })
	if err := os.WriteFile(filepath.Join(harborPhaseDir, HarborEndRequestFile), nil, 0o644); err != nil {
		t.Fatal(err)
	}

	rt.harborEndPhase()

	if calls := admin.Calls(); !slices.Equal(calls, []string{"POST /admin/agent_exited"}) {
		t.Errorf("admin calls = %q", calls)
	}
	if got, err := os.ReadFile(filepath.Join(harborPhaseDir, HarborEndedFile)); err != nil || string(got) != "ok\n" {
		t.Errorf("the end of the phase was reported as %q, %v", got, err)
	}
}

func TestHarborCaptureStartsFromAnEmptyDirectory(t *testing.T) {
	admin := newAdminServer(t)
	rt, _ := testRuntime(t, admin, time.Minute, "true")
	_, capture := useHarborDirs(t, `ls -A "$1" > /dev/null 2>&1 && exit 3; mkdir -p "$1"`)
	if err := os.MkdirAll(capture, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(capture, "stale"), []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}

	if err := rt.harborCapture(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(capture, "stale")); !os.IsNotExist(err) {
		t.Errorf("a stale capture file survived: %v", err)
	}
}

func TestHarborCaptureReportsAFailedScript(t *testing.T) {
	admin := newAdminServer(t)
	rt, _ := testRuntime(t, admin, time.Minute, "true")
	useHarborDirs(t, "exit 7")

	if err := rt.harborCapture(); err == nil {
		t.Fatal("a failed capture script was not reported")
	}
}

func TestHarborCapturesNothingWhenTheAgentPhaseDidNotEnd(t *testing.T) {
	// Waits out the retries of the daemon call; the other test that does runs beside it.
	t.Parallel()
	admin := newAdminServer(t)
	rt, _ := testRuntime(t, admin, time.Minute, "true")
	rt.cfg.AdminSocketPath = filepath.Join(t.TempDir(), "missing.sock")
	_, capture := useHarborDirs(t, `mkdir -p "$1" && touch "$1/ran"`)

	if err := rt.harborCapture(); err == nil {
		t.Fatal("a capture without the daemon's end of the agent phase succeeded")
	}
	if _, err := os.Stat(filepath.Join(capture, "ran")); !os.IsNotExist(err) {
		t.Error("the capture script ran although the agent phase did not end")
	}
}

func TestHarborStateFilesAreWrittenWhole(t *testing.T) {
	state, _ := useHarborDirs(t, "true")
	if err := writeState(state, HarborDoneFile, "ok"); err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(state, HarborDoneFile))
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "ok\n" {
		t.Errorf("state file = %q", got)
	}
	if _, err := os.Stat(filepath.Join(state, HarborDoneFile+".tmp")); !os.IsNotExist(err) {
		t.Error("the temporary file was left behind")
	}
}

func TestHarborLooksUpHostsInFilesFirst(t *testing.T) {
	for _, name := range []string{"SSE_HTTP_PORT", "SSE_DAEMON_SOCKET", "SSE_ADMIN_SOCKET"} {
		t.Setenv(name, "")
	}
	useHarborDirs(t, "true")
	nsswitch := filepath.Join(t.TempDir(), "nsswitch.conf")
	if err := os.WriteFile(nsswitch, []byte("passwd:         files\nhosts:          files dns\nnetworks:       files\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	saved := harborNsswitch
	harborNsswitch = nsswitch
	t.Cleanup(func() { harborNsswitch = saved })
	rt, _ := testRuntime(t, newAdminServer(t), time.Minute, "true")
	rt.cfg.DaemonBinaryPath = filepath.Join(t.TempDir(), "missing-daemon")

	if code := Harbor.Run(rt); code == 0 {
		t.Fatal("the harbor mode ran without its daemon")
	}
	got, _ := os.ReadFile(nsswitch)
	if want := "hosts: files\npasswd:         files\nnetworks:       files\n"; string(got) != want {
		t.Errorf("nsswitch.conf = %q, want %q", got, want)
	}
}

func TestHarborWritesAHostsLineWithoutAnNsswitchConf(t *testing.T) {
	nsswitch := filepath.Join(t.TempDir(), "nsswitch.conf")
	if err := lookUpHostsInFiles(nsswitch); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(nsswitch); string(got) != HostsFromFiles+"\n" {
		t.Errorf("nsswitch.conf = %q", got)
	}
}

func TestHarborTakesNoAgentCommand(t *testing.T) {
	cfg := defaultConfig()
	Harbor.(Configurer).Configure(&cfg)
	if !cfg.AgentCommandOptional {
		t.Error("the harbor mode requires an agent command")
	}
}
