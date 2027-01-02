package entrypoint

import (
	"cmp"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"syscall"
	"time"
)

// assistantUser is the user of the web UI's assistant, which a person can
// start in the container of a run. The sandbox tool image has it.
const assistantUser = "sse-assistant"

// projectTimeout bounds the request for the project's description.
const projectTimeout = 30 * time.Second

// letAssistantRead opens the project's source tree to the assistant's group,
// for reading. The daemon closes the tree to everyone but its owner for the
// checks that grade, so this must come after the last of them.
func (rt *Runtime) letAssistantRead() error {
	if !isRoot() {
		return nil
	}
	assistant, err := lookupAccount(assistantUser)
	if err != nil {
		return nil // an image without one
	}
	source, err := fetchSourceDir(rt.cfg.AdminSocketPath)
	if err != nil {
		return err
	}
	// Not through a link, which the agent could have put there.
	dir, err := os.OpenFile(source, os.O_RDONLY|syscall.O_DIRECTORY|syscall.O_NOFOLLOW, 0)
	if err != nil {
		return err
	}
	defer dir.Close()
	return cmp.Or(dir.Chown(-1, int(assistant.gid)), dir.Chmod(0o750))
}

// fetchSourceDir asks the daemon where the project's source tree is.
func fetchSourceDir(socket string) (string, error) {
	resp, err := adminClient(socket, projectTimeout).Get("http://unix/project")
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return "", fmt.Errorf("the admin socket returned HTTP %d", resp.StatusCode)
	}
	var project struct {
		Source string `json:"source"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&project); err != nil {
		return "", fmt.Errorf("invalid project: %w", err)
	}
	if project.Source == "" {
		return "", fmt.Errorf("the project has no source tree")
	}
	return project.Source, nil
}
