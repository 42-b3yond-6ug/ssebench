package entrypoint

import (
	"os"
	"path/filepath"
	"syscall"
)

// JudgeEnv carries the detect judge's model, proxy key, budget and endpoint,
// as JSON. The CLI sets it only on the container that runs the evaluator.
const JudgeEnv = "SSE_JUDGE"

// JudgeFileEnv tells the evaluator where [stashJudge] left the judge's
// settings. It is set in the evaluator's environment only.
const JudgeFileEnv = "SSE_JUDGE_FILE"

// DefaultJudgePath is where the judge's settings are kept for the evaluator,
// next to the admin socket in a root-only directory.
const DefaultJudgePath = "/run/ssebench/judge.json"

// stashJudge moves [JudgeEnv] out of the environment into a file only root can
// read, before any process starts: the daemon, the MCP server, the plugins,
// the agent and the task scripts inherit the entrypoint's environment, and the
// judge's key must reach the evaluator alone. It reports whether a judge was
// given. An existing directory keeps its mode: in sidecar mode it is the
// socket volume, which the agent must be able to traverse.
func stashJudge(path string) (bool, error) {
	value, ok := os.LookupEnv(JudgeEnv)
	if err := os.Unsetenv(JudgeEnv); err != nil {
		return false, err
	}
	if !ok || value == "" {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return false, err
	}
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return false, err
	}
	defer f.Close()
	// O_CREATE's mode does not apply to a file that was already there.
	if err := f.Chmod(0o600); err != nil {
		return false, err
	}
	if isRoot() {
		if err := f.Chown(0, 0); err != nil {
			return false, err
		}
	}
	if _, err := f.WriteString(value); err != nil {
		return false, err
	}
	return true, nil
}
