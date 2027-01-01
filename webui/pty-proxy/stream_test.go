package main

import (
	"bytes"
	"io"
	"strings"
	"testing"
	"testing/iotest"
)

func streamed(r io.Reader) []string {
	var sent []string
	streamPTYOutput(r, make(chan struct{}), func(data string) { sent = append(sent, data) })
	return sent
}

func TestStreamKeepsCharactersWhole(t *testing.T) {
	want := strings.Repeat("aé─😀", 3)
	for name, r := range map[string]io.Reader{
		"one byte at a time": iotest.OneByteReader(strings.NewReader(want)),
		"half reads":         iotest.HalfReader(strings.NewReader(want)),
		"full buffers":       strings.NewReader(want),
	} {
		sent := streamed(r)
		if got := strings.Join(sent, ""); got != want {
			t.Errorf("%s: got %q, want %q", name, got, want)
		}
		for _, data := range sent {
			if strings.ToValidUTF8(data, "") != data {
				t.Errorf("%s: a message splits a character: %q", name, data)
			}
		}
	}
}

func TestStreamKeepsCharactersWholeAcrossTheBuffer(t *testing.T) {
	want := "a" + strings.Repeat("─", 40000)
	sent := streamed(strings.NewReader(want))
	if strings.Join(sent, "") != want {
		t.Error("the output changed")
	}
	for i, data := range sent {
		if strings.ToValidUTF8(data, "") != data {
			t.Errorf("message %d splits a character", i)
		}
	}
}

func TestStreamPassesOnBytesThatAreNoText(t *testing.T) {
	// Latin-1, a lone continuation byte, and a character that never ends
	want := []byte{'a', 0xe9, 'b', 0x80, 'c', 0xe2, 0x94}
	sent := streamed(iotest.OneByteReader(bytes.NewReader(want)))
	if got := strings.Join(sent, ""); got != string(want) {
		t.Errorf("got %q, want %q", got, want)
	}
}
