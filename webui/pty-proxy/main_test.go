package main

import (
	"reflect"
	"testing"
)

func TestParseArgsTakesTheCommandAfterDashes(t *testing.T) {
	payload := "'; touch /tmp/pwned; echo '"
	for _, tc := range []struct {
		argv []string
		name string
		args []string
	}{
		{
			[]string{"--", "ssebench", "runs", "exec", "--tty", "run-1", "--", "bash"},
			"ssebench", []string{"runs", "exec", "--tty", "run-1", "--", "bash"},
		},
		// The dashes are optional, and no argument is read by a shell.
		{[]string{"prog", "--workdir", payload}, "prog", []string{"--workdir", payload}},
	} {
		name, args, err := parseArgs(tc.argv)
		if err != nil {
			t.Fatal(err)
		}
		if name != tc.name || !reflect.DeepEqual(args, tc.args) {
			t.Errorf("got %q %q, want %q %q", name, args, tc.name, tc.args)
		}
	}
}

func TestParseArgsRejectsNoCommandAndOptions(t *testing.T) {
	for _, argv := range [][]string{nil, {"--"}, {"--workdir", "/src", "bash"}, {"-c", "id"}} {
		if _, _, err := parseArgs(argv); err == nil {
			t.Errorf("%q accepted", argv)
		}
	}
}
