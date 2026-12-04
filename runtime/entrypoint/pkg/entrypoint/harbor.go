package entrypoint

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"time"
)

// Harbor serves the agent of a task that `ssebench dataset export --format
// harbor` wrote, from a container next to the agent's. It starts the daemon
// without its HTTP listener, stages the exploit workspace and starts the MCP
// server, which the agent reaches on the network namespace the two containers
// share; the agent's source tree and archive are volumes shared with the
// agent's container. When root asks for it, once Harbor has stopped the
// agent's container, it ends the agent phase and captures the agent's
// deliverable for the verifier, which grades it in a fresh container.
var Harbor Mode = harbor{}

// The files through which root in this container drives the mode: it is
// ready once the tools serve; [HarborRequestFile] asks for the capture, and
// [HarborDoneFile] says it ended, with "ok" or why it failed.
const (
	HarborReadyFile   = "ready"
	HarborRequestFile = "capture.request"
	HarborDoneFile    = "capture.done"
)

// harborStateDir holds the files above; only root reaches it. harborCaptureDir
// is where the capture goes, for Harbor to collect. Tests replace both and
// harborResolvConf.
var (
	harborStateDir   = "/run/ssebench-harbor"
	harborCaptureDir = "/var/lib/ssebench/capture"
	harborResolvConf = "/etc/resolv.conf"
	harborPoll       = 500 * time.Millisecond
)

// NoResolver is the resolv.conf of the grader and the verifier: a name server
// that is not there. Harbor's egress proxy resolves every name and accepts
// every connection before it drops it, where an SSEBench run container can
// resolve no outside name, so a test suite that skips its network tests in an
// SSEBench run would fail them here.
const NoResolver = "nameserver 127.0.0.1\n"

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
	if err := os.WriteFile(harborResolvConf, []byte(NoResolver), 0o644); err != nil {
		logger.Error("Failed to remove the name server", "file", harborResolvConf, "err", err)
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
	if err := writeState(HarborReadyFile, "ok"); err != nil {
		logger.Error("Failed to mark the tools ready", "err", err)
		return 1
	}
	logger.Info("Serving the agent's tools; waiting for the capture request")

	waitForFile(filepath.Join(harborStateDir, HarborRequestFile))
	logger.Info("Capture requested: ending the agent phase")

	outcome := "ok"
	if err := rt.harborCapture(); err != nil {
		logger.Error("Capture failed", "err", err)
		outcome = err.Error()
	}
	if err := writeState(HarborDoneFile, outcome); err != nil {
		logger.Error("Failed to report the capture", "err", err)
	}

	// Harbor collects the capture, then stops the container.
	rt.keptAlive.Store(true)
	for {
		time.Sleep(time.Hour)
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
func writeState(name, content string) error {
	path := filepath.Join(harborStateDir, name)
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, []byte(content+"\n"), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// waitForFile blocks until path exists.
func waitForFile(path string) {
	for {
		if _, err := os.Lstat(path); err == nil {
			return
		} else if !errors.Is(err, os.ErrNotExist) {
			logger.Warn("Cannot check for the request", "path", path, "err", err)
		}
		time.Sleep(harborPoll)
	}
}
