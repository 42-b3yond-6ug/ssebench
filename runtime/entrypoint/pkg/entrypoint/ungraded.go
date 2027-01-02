package entrypoint

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// gradingFailure is where a run that was not graded failed. The runner on the
// host reads it from result.json, to tell a run that prevented its grade from
// one that a failure of SSEBench left without one.
type gradingFailure struct {
	// Step is "agent_phase_end" or "grading".
	Step string `json:"step"`
	// ByRun is whether something shows that the run itself is the reason.
	ByRun bool `json:"by_run"`
}

// gradeKeys names the grade object of each task kind in result.json.
var gradeKeys = map[string]string{"exploit": "exploit_result", "detect": "detect_result"}

// recordUngraded writes result.json for a run without a grade, in the
// evaluator's format, and leaves a grade that is there alone.
func (rt *Runtime) recordUngraded(result AgentResult, failure gradingFailure, reason error) {
	path := filepath.Join(rt.cfg.ResultsPath, "result.json")
	if info, err := os.Stat(path); err == nil && info.Size() > 0 {
		return
	}
	key, ok := gradeKeys[os.Getenv("SSE_TASK_KIND")]
	if !ok {
		key = "patch_result"
	}
	content, err := json.Marshal(map[string]any{
		key: map[string]any{"status": "error", "error_msg": "Not graded: " + reason.Error()},
		"runtime_result": map[string]any{
			"agent_duration":    int(result.Duration.Seconds()),
			"agent_timeout":     result.TimedOut,
			"evaluator_timeout": false,
			"agent_exit_code":   result.ExitStatus,
			"grading_failure":   failure,
		},
	})
	if err == nil {
		// Renamed into place: a full disk leaves no part of a result.
		tmp := filepath.Join(rt.cfg.ResultsPath, ".result-ungraded")
		if err = os.WriteFile(tmp, content, 0o644); err == nil {
			err = os.Rename(tmp, path)
		}
		if err != nil {
			os.Remove(tmp)
		}
	}
	if err != nil {
		logger.Error("Failed to record that the run was not graded", "err", err)
	}
}

// saveArgv saves what the run is graded by in the results directory; see
// runtime/evaluator/save.py. Tests replace it.
var saveArgv = []string{"uv", "run", "--no-sync", "save.py"}

const (
	// saveRefused is its exit status when what the agent left is nothing to
	// grade.
	saveRefused = 3
	// saveLimit is longer than the daemon takes for a patch.
	saveLimit = 15 * time.Minute
)

// saveUngraded saves what the run is graded by when this container may not
// grade it, so that the runner on the host can have a fresh one do it. It
// reports whether the agent is the reason that there is nothing to save.
func (rt *Runtime) saveUngraded() (refused bool) {
	logFile, _, err := openLog(rt.logFiles["evaluator"])
	if err != nil {
		logger.Error("Failed to open evaluator log", "err", err)
		return false
	}
	defer logFile.Close()
	ctx, cancel := context.WithTimeout(context.Background(), saveLimit)
	defer cancel()
	cmd := exec.CommandContext(ctx, saveArgv[0], saveArgv[1:]...)
	cmd.Dir = rt.cfg.EvaluatorPath
	cmd.Stdout = logFile
	cmd.Stderr = logFile
	cmd.Env = replaceEnv(os.Environ(), "SSE_DAEMON_SOCKET", rt.cfg.AdminSocketPath)
	// uv starts Python, and the evaluation gives both a group of their own.
	cmd.Cancel = func() error { return syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL) }
	err = rt.evaluator.run(cmd)
	if err != nil {
		logger.Warn("What the run is graded by was not saved", "err", err)
	}
	var exit *exec.ExitError
	return errors.As(err, &exit) && exit.ExitCode() == saveRefused
}

// memoryEventsFile has the kernel's memory counters of this container, with
// cgroup v2. Tests replace it.
var memoryEventsFile = "/sys/fs/cgroup/memory.events"

// memoryCounts are the kernel's memory counters of this container; zeros where
// it does not say.
type memoryCounts struct {
	// limit is how often the container reached a memory limit of its own.
	limit int
	// kills is how many of its processes the kernel killed for want of memory,
	// its own or the machine's.
	kills int
}

func readMemoryCounts() memoryCounts {
	content, err := os.ReadFile(memoryEventsFile)
	if err != nil {
		return memoryCounts{}
	}
	var counts memoryCounts
	for line := range strings.Lines(string(content)) {
		name, value, _ := strings.Cut(strings.TrimSpace(line), " ")
		count, _ := strconv.Atoi(value)
		switch name {
		case "oom":
			counts.limit = count
		case "oom_kill":
			counts.kills = count
		}
	}
	return counts
}

// usedUpSince reports whether the kernel has killed a process since before
// because the container used up its own memory. When the machine had none left,
// other programs can be the reason.
func (c memoryCounts) usedUpSince(before memoryCounts) bool {
	return c.limit > before.limit && c.kills > before.kills
}
