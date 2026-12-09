package tinyacl

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestIsLocal(t *testing.T) {
	for remote, want := range map[string]bool{
		"127.0.0.1:5000": true,
		"[::1]:5000":     true,
		"203.0.113.7:80": false,
		"localhost:80":   false,
		"not an address": false,
	} {
		if got := IsLocal(remote); got != want {
			t.Errorf("IsLocal(%q) = %v, want %v", remote, got, want)
		}
	}
}

func TestLocalOnly(t *testing.T) {
	h := LocalOnly(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { _, _ = w.Write([]byte("ok")) }))
	for remote, want := range map[string]int{"127.0.0.1:5000": http.StatusOK, "203.0.113.7:80": http.StatusForbidden} {
		r := httptest.NewRequest(http.MethodGet, "/", nil)
		r.RemoteAddr = remote
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != want {
			t.Errorf("a request from %s got %d, want %d", remote, w.Code, want)
		}
	}
}
