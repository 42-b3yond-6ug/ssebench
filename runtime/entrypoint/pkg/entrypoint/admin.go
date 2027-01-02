package entrypoint

import (
	"context"
	"fmt"
	"net"
	"net/http"
	"strings"
	"time"
)

// replaceEnv returns env with any existing entries for key removed and a single
// key=value appended, so the child process sees exactly one value for key.
func replaceEnv(env []string, key, value string) []string {
	prefix := key + "="
	out := make([]string, 0, len(env)+1)
	for _, e := range env {
		if !strings.HasPrefix(e, prefix) {
			out = append(out, e)
		}
	}
	return append(out, prefix+value)
}

// agentExitedTimeout bounds POST /admin/agent_exited, which closes the agent's
// directories to the task runner and so walks the whole source tree.
// Tests shorten it.
var agentExitedTimeout = 10 * time.Minute

// adminClient returns an HTTP client that dials the daemon's admin Unix socket,
// with a time limit for each request. The socket is root-only (0600); the
// entrypoint runs as root.
func adminClient(socketPath string, timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				var d net.Dialer
				return d.DialContext(ctx, "unix", socketPath)
			},
		},
	}
}

// notifyAgentExited tells the daemon over the admin socket that the agent phase
// has ended, and waits until the daemon has stopped the agent's processes and
// closed its directories to the task runner. It retries briefly so a slow
// admin-socket bind does not lose the signal.
func (rt *Runtime) notifyAgentExited() error {
	socket := rt.cfg.AdminSocketPath
	client := adminClient(socket, agentExitedTimeout)

	var lastErr error
	for i := 0; i < 10; i++ {
		req, err := http.NewRequest(http.MethodPost, "http://unix/admin/agent_exited", strings.NewReader("{}"))
		if err != nil {
			lastErr = err
			break
		}
		req.Header.Set("Content-Type", "application/json")

		resp, err := client.Do(req)
		if err == nil {
			resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				logger.Info("Signalled agent phase end to daemon")
				return nil
			}
			lastErr = fmt.Errorf("admin socket returned HTTP %d", resp.StatusCode)
		} else {
			lastErr = err
		}
		time.Sleep(500 * time.Millisecond)
	}
	return lastErr
}
