// Package tinyacl guards HTTP handlers that only clients on this host may reach.
package tinyacl

import (
	"net"
	"net/http"
)

// LocalOnly serves h to clients that connect from this host and answers 403 Forbidden to every other client.
func LocalOnly(h http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !IsLocal(r.RemoteAddr) {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		h.ServeHTTP(w, r)
	})
}

// IsLocal reports whether a request's remote address, host:port, is a client on this host.
func IsLocal(remote string) bool {
	host, _, err := net.SplitHostPort(remote)
	if err != nil {
		return false
	}
	ip := net.ParseIP(host)
	if ip == nil {
		return false
	}
	return ip.IsLoopback() || ip.IsPrivate()
}
