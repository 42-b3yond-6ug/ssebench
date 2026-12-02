package entrypoint

import (
	"errors"
	"io"
	"os"
	"path/filepath"
	"syscall"
)

// JudgeSettingsFile is where the CLI leaves the detect judge's model, proxy
// key, budget and prices, as JSON, for the container that runs the evaluator:
// a file in the results directory, never the container's environment, which
// every `docker exec` session inherits whatever user it runs as.
const JudgeSettingsFile = "judge-settings.json"

// JudgeFileEnv tells the evaluator where [stashJudge] kept the judge's
// settings. It is set in the evaluator's environment only.
const JudgeFileEnv = "SSE_JUDGE_FILE"

// DefaultJudgePath is where the judge's settings are kept for the evaluator,
// next to the admin socket in a root-only directory.
const DefaultJudgePath = "/run/ssebench/judge.json"

// maxJudgeSettings bounds what is read from the results directory.
const maxJudgeSettings = 64 << 10

// stashJudge moves the judge's settings from [JudgeSettingsFile] in the
// results directory to path, a file only root can read, and removes the
// original, before any process starts: the results directory is the host's
// run directory, and the key must reach the evaluator alone. It reports
// whether a judge was given. An existing directory keeps its mode: in sidecar
// mode it is the socket volume, which the agent must be able to traverse.
func stashJudge(resultsDir, path string) (bool, error) {
	source := filepath.Join(resultsDir, JudgeSettingsFile)
	f, err := os.OpenFile(source, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if errors.Is(err, os.ErrNotExist) {
		return false, nil
	}
	if err != nil {
		_ = os.Remove(source)
		return false, err
	}
	data, err := io.ReadAll(io.LimitReader(f, maxJudgeSettings))
	f.Close()
	if rmErr := os.Remove(source); err == nil && rmErr != nil {
		err = rmErr
	}
	if err != nil {
		return false, err
	}
	if len(data) == 0 {
		return false, nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return false, err
	}
	out, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_TRUNC|syscall.O_NOFOLLOW, 0o600)
	if err != nil {
		return false, err
	}
	defer out.Close()
	// O_CREATE's mode does not apply to a file that was already there.
	if err := out.Chmod(0o600); err != nil {
		return false, err
	}
	if isRoot() {
		if err := out.Chown(0, 0); err != nil {
			return false, err
		}
	}
	if _, err := out.Write(data); err != nil {
		return false, err
	}
	return true, nil
}
