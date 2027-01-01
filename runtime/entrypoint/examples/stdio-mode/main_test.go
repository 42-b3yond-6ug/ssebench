package main

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"testing"

	"github.com/42-b3yond-6ug/ssebench/runtime/entrypoint/pkg/entrypoint"
)

// helperEnv makes the test binary run the entrypoint instead of the tests, so
// a test can start it as a process and read what it writes to each stream.
const helperEnv = "STDIO_MODE_TEST_ENTRYPOINT"

func TestMain(m *testing.M) {
	register()
	if os.Getenv(helperEnv) != "" {
		entrypoint.Main()
		return
	}
	os.Exit(m.Run())
}

// runStdio runs the entrypoint with --mode stdio and no command, feeds it
// input on stdin, and returns what it wrote to stdout and stderr.
func runStdio(t *testing.T, input, results string) (stdout, stderr string) {
	t.Helper()
	cmd := exec.Command(os.Args[0], "--mode", "stdio")
	cmd.Env = append(os.Environ(),
		helperEnv+"=1",
		"SSE_ARCHIVE="+t.TempDir(),
		"SSE_RESULTS="+results,
		// Under a CPU limit the entrypoint chooses this itself, and logs that to stderr before the mode is set up.
		"GOMAXPROCS=1",
	)
	cmd.Stdin = strings.NewReader(input)
	var out, errOut bytes.Buffer
	cmd.Stdout = &out
	cmd.Stderr = &errOut
	if err := cmd.Run(); err != nil {
		t.Fatalf("entrypoint: %v; stdout %q, stderr %q", err, out.String(), errOut.String())
	}
	return out.String(), errOut.String()
}

func TestStdoutCarriesOnlyTheProtocol(t *testing.T) {
	if got, want := entrypoint.Modes(), []string{"harbor", "sandbox", "sidecar", "stdio"}; !slices.Equal(got, want) {
		t.Fatalf("Modes() = %v, want %v", got, want)
	}
	results := t.TempDir()

	// An empty line and a last line without a newline are lines too.
	stdout, stderr := runStdio(t, "hello\n\nworld", results)

	if want := "echo: hello\necho: \necho: world\n"; stdout != want {
		t.Errorf("stdout = %q, want %q", stdout, want)
	}
	if stderr != "" {
		t.Errorf("stderr = %q, want it empty", stderr)
	}
	log, err := os.ReadFile(filepath.Join(results, "entrypoint.log"))
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(log), "msg=\"Input ended\" lines=3") {
		t.Errorf("entrypoint.log = %q, want the mode's log line", log)
	}
}
