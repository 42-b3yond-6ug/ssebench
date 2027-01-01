package main

import (
	"encoding/json"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// TestMain lets a test run this binary as the program itself
func TestMain(m *testing.M) {
	if os.Getenv("PTY_PROXY_TEST_MAIN") != "" {
		main()
		return
	}
	os.Exit(m.Run())
}

// proxied returns the messages that pty-proxy sends for a command
func proxied(t *testing.T, command ...string) []ServerMessage {
	t.Helper()
	cmd := exec.Command(os.Args[0], command...)
	cmd.Env = append(os.Environ(), "PTY_PROXY_TEST_MAIN=1")
	out, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	var messages []ServerMessage
	for _, line := range strings.Split(strings.TrimSpace(string(out)), "\n") {
		var message ServerMessage
		if err := json.Unmarshal([]byte(line), &message); err != nil {
			t.Fatalf("%q: %v", line, err)
		}
		messages = append(messages, message)
	}
	return messages
}

func TestLastOutputComesBeforeTheExit(t *testing.T) {
	// Without the wait, some of these runs lose it
	lost := 0
	for range 200 {
		output := ""
		messages := proxied(t, "printf", "last words")
		for _, message := range messages[:len(messages)-1] {
			output += message.Data
		}
		if messages[len(messages)-1].Type != "exit" || output != "last words" {
			lost++
		}
	}
	if lost > 0 {
		t.Errorf("%d of 200 runs lost their output", lost)
	}
}

func TestExitDoesNotWaitForAProcessLeftBehind(t *testing.T) {
	start := time.Now()
	messages := proxied(t, "sh", "-c", "trap '' HUP; sleep 30 & echo $!")
	took := time.Since(start)
	pid, err := strconv.Atoi(strings.TrimSpace(messages[0].Data))
	if err != nil {
		t.Fatal(err)
	}
	if err := syscall.Kill(pid, syscall.SIGKILL); err != nil {
		t.Errorf("the process was not left behind: %v", err)
	}
	if messages[len(messages)-1].Type != "exit" || took > 20*time.Second {
		t.Errorf("exited after %s with %+v", took, messages)
	}
}
