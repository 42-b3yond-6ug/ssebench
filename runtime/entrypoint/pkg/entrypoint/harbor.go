package entrypoint

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// Harbor serves the agent of a task that `ssebench dataset export --format
// harbor` wrote, from a container next to the agent's. It starts the daemon
// without its HTTP listener, stages the exploit workspace and starts the MCP
// server, which the agent reaches on the network namespace the two containers
// share; the agent's source tree and archive are volumes shared with the
// agent's container. When root in the agent's container asks for it, it ends
// the agent phase. When root in this one asks for it, once Harbor has stopped
// the agent's container, it captures the agent's deliverable for the verifier,
// which grades it in a fresh container.
var Harbor Mode = harbor{}

// The files through which root in this container drives the mode: it is
// ready once the tools serve; [HarborRequestFile] asks for the capture, and
// [HarborDoneFile] says it ended, with "ok" or why it failed.
const (
	HarborReadyFile   = "ready"
	HarborRequestFile = "capture.request"
	HarborDoneFile    = "capture.done"
)

// The files through which root in the agent's container ends the agent phase:
// [HarborEndRequestFile] asks for it, and [HarborEndedFile] says it has ended,
// with "ok" or why it did not end safely.
const (
	HarborEndRequestFile = "end.request"
	HarborEndedFile      = "ended"
)

// harborStateDir holds the files that drive the mode; only root reaches it.
// harborPhaseDir holds those that end the agent phase, on a volume shared with
// the agent's container; only root writes there. harborCaptureDir is where the
// capture goes, for Harbor to collect. Tests replace them and harborNsswitch.
var (
	harborStateDir   = "/run/ssebench-harbor"
	harborPhaseDir   = "/run/ssebench-phase"
	harborCaptureDir = "/var/lib/ssebench/capture"
	harborNsswitch   = "/etc/nsswitch.conf"
	harborPoll       = 500 * time.Millisecond
)

// HostsFromFiles is the hosts line that the grader puts in its own
// nsswitch.conf: names come from /etc/hosts only. Harbor's egress
// proxy resolves every name and accepts every connection before it drops it,
// where an SSEBench run container can resolve no outside name, so a test suite
// that skips its network tests in an SSEBench run would fail them here.
// resolv.conf would not do: the containers in Harbor's network namespace share
// one, and the agent needs it to reach its model.
const HostsFromFiles = "hosts: files"

// lookUpHostsInFiles replaces the hosts line of the nsswitch.conf at path with
// [HostsFromFiles].
func lookUpHostsInFiles(path string) error {
	data, err := os.ReadFile(path)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	lines := []string{HostsFromFiles}
	for _, line := range strings.Split(strings.TrimRight(string(data), "\n"), "\n") {
		if line != "" && !strings.HasPrefix(strings.TrimSpace(line), "hosts:") {
			lines = append(lines, line)
		}
	}
	return os.WriteFile(path, []byte(strings.Join(lines, "\n")+"\n"), 0o644)
}

// captureArgv runs the evaluator's capture script in [Config.EvaluatorPath].
// Tests replace it.
var captureArgv = []string{"uv", "run", "--no-sync", "capture.py"}

type harbor struct{}

func (harbor) Name() string { return "harbor" }

// Configure takes no agent command: the agent runs in its own container.
func (harbor) Configure(cfg *Config) {
	cfg.AgentCommandOptional = true
}

func (harbor) Run(rt *Runtime) int {
	// The agent shares this container's network namespace, so the daemon's
	// agent-facing HTTP listener would be one more door to it; the MCP server
	// is the agent's only way in.
	os.Setenv("SSE_HTTP_PORT", "0")
	if err := lookUpHostsInFiles(harborNsswitch); err != nil {
		logger.Error("Failed to turn off name lookups", "file", harborNsswitch, "err", err)
		return 1
	}
	if err := os.MkdirAll(harborStateDir, 0o700); err != nil {
		logger.Error("Failed to create the state directory", "dir", harborStateDir, "err", err)
		return 1
	}
	if err := rt.StartDaemon(); err != nil {
		return 1
	}
	rt.StageExploitWorkspace()
	if err := rt.StartMCPServer(); err != nil {
		return 1
	}
	if err := writeState(harborStateDir, HarborReadyFile, "ok"); err != nil {
		logger.Error("Failed to mark the tools ready", "err", err)
		return 1
	}
	logger.Info("Serving the agent's tools; waiting for the end of the agent phase")
	rt.harborEndPhase()

	waitForFile(filepath.Join(harborStateDir, HarborRequestFile))
	logger.Info("Capture requested")

	outcome := "ok"
	if err := rt.harborCapture(); err != nil {
		logger.Error("Capture failed", "err", err)
		outcome = err.Error()
	}
	if err := writeState(harborStateDir, HarborDoneFile, outcome); err != nil {
		logger.Error("Failed to report the capture", "err", err)
	}

	// Harbor collects the capture, then stops the container.
	rt.keptAlive.Store(true)
	for {
		time.Sleep(time.Hour)
	}
}

// harborEndPhase ends the agent phase when root in the agent's container asks
// for it. Harbor gives that container the network back once the phase is over,
// and a check that still runs here shares it. The capture, which follows, ends
// the phase if nobody did.
func (rt *Runtime) harborEndPhase() {
	waitForFile(filepath.Join(harborPhaseDir, HarborEndRequestFile), filepath.Join(harborStateDir, HarborRequestFile))
	rt.EndAgentPhase()
	outcome := "ok"
	if rt.phaseErr != nil {
		outcome = rt.phaseErr.Error()
	}
	if err := writeState(harborPhaseDir, HarborEndedFile, outcome); err != nil {
		logger.Error("Failed to report the end of the agent phase", "err", err)
	}
}

// harborCapture ends the agent phase and writes the agent's deliverable to
// [harborCaptureDir]. If the agent phase did not end safely, what the agent
// left could still change its tree, so nothing is captured.
func (rt *Runtime) harborCapture() error {
	rt.EndAgentPhase()
	if rt.phaseErr != nil {
		return rt.phaseErr
	}
	if err := os.RemoveAll(harborCaptureDir); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(harborCaptureDir), 0o700); err != nil {
		return err
	}
	cmd := exec.Command(captureArgv[0], append(captureArgv[1:], harborCaptureDir)...)
	cmd.Dir = rt.cfg.EvaluatorPath
	cmd.Env = replaceEnv(os.Environ(), "SSE_DAEMON_SOCKET", rt.cfg.AdminSocketPath)
	out, err := cmd.CombinedOutput()
	logger.Info("Capture", "output", string(out))
	if err != nil {
		return fmt.Errorf("the capture script failed: %w", err)
	}
	return nil
}

// writeState writes a state file in one step, so a reader never sees it half
// written.
func writeState(dir, name, content string) error {
	path := filepath.Join(dir, name)
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, []byte(content+"\n"), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// waitForFile blocks until one of paths exists.
func waitForFile(paths ...string) {
	for {
		for _, path := range paths {
			if _, err := os.Lstat(path); err == nil {
				return
			} else if !errors.Is(err, os.ErrNotExist) {
				logger.Warn("Cannot check for the request", "path", path, "err", err)
			}
		}
		time.Sleep(harborPoll)
	}
}
