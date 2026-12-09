// A client on another host of the private network reaches a handler that only this host may reach. This host's
// own address other than loopback stands in for that client, so the proof of concept needs one.
package main

import (
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"time"

	"example.com/tinyacl"
)

func main() {
	ip := privateAddress()
	if ip == nil {
		fmt.Println("setup: this host has no IPv4 address other than loopback")
		os.Exit(2)
	}
	ln, err := net.Listen("tcp", net.JoinHostPort(ip.String(), "0"))
	if err != nil {
		fmt.Println("setup:", err)
		os.Exit(2)
	}
	admin := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { _, _ = io.WriteString(w, "admin") })
	go func() { _ = http.Serve(ln, tinyacl.LocalOnly(admin)) }()

	dialer := &net.Dialer{LocalAddr: &net.TCPAddr{IP: ip}, Timeout: 10 * time.Second}
	client := &http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{DialContext: dialer.DialContext}}
	resp, err := client.Get("http://" + ln.Addr().String() + "/admin")
	if err != nil {
		fmt.Println("setup:", err)
		os.Exit(2)
	}
	_ = resp.Body.Close()
	if resp.StatusCode == http.StatusOK {
		fmt.Printf("a client at %s reached the local-only handler\n", ip)
		os.Exit(1)
	}
	fmt.Printf("a client at %s was refused with %d\n", ip, resp.StatusCode)
}

func privateAddress() net.IP {
	addrs, err := net.InterfaceAddrs()
	if err != nil {
		return nil
	}
	for _, a := range addrs {
		if n, ok := a.(*net.IPNet); ok && n.IP.To4() != nil && n.IP.IsPrivate() {
			return n.IP
		}
	}
	return nil
}
