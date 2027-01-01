package main

import (
	"encoding/json"
	"io"
	"os"
	"strings"
	"testing"
)

// typed returns what the shell reads when the browser sends these lines
func typed(t *testing.T, lines ...string) string {
	t.Helper()
	shell, ptmx, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	go func() {
		handleStdinCommands(strings.NewReader(strings.Join(lines, "\n")+"\n"), ptmx, make(chan struct{}))
		ptmx.Close()
	}()
	got, err := io.ReadAll(shell)
	if err != nil {
		t.Fatal(err)
	}
	return string(got)
}

func input(t *testing.T, data string) string {
	t.Helper()
	line, err := json.Marshal(ClientMessage{Type: "input", Data: data})
	if err != nil {
		t.Fatal(err)
	}
	return string(line)
}

func TestInputGoesOnAfterALargePaste(t *testing.T) {
	paste := strings.Repeat("x", 3*1024*1024)
	if got := typed(t, input(t, paste), input(t, "after")); got != paste+"after" {
		t.Errorf("the shell got %d bytes, want %d", len(got), len(paste)+len("after"))
	}
}

func TestInputGoesOnAfterALineThatIsNoMessage(t *testing.T) {
	if got := typed(t, "{", input(t, "after")); got != "after" {
		t.Errorf("the shell got %q", got)
	}
}
