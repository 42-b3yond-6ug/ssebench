package entrypoint

import (
	"fmt"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

// serveProject answers GET /project on a Unix socket with a project at source.
func serveProject(t *testing.T, source string) (socket string) {
	t.Helper()
	// Unix socket paths are short; t.TempDir() can exceed the limit.
	dir, err := os.MkdirTemp("", "ep")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(dir) })
	socket = filepath.Join(dir, "admin.sock")
	listener, err := net.Listen("unix", socket)
	if err != nil {
		t.Fatal(err)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /project", func(w http.ResponseWriter, _ *http.Request) {
		fmt.Fprintf(w, `{"id":"t","source":%q}`, source)
	})
	server := &http.Server{Handler: mux}
	go func() { _ = server.Serve(listener) }()
	t.Cleanup(func() { server.Close() })
	return socket
}

func TestTheAssistantCanReadTheSourceTreeOfAKeptRun(t *testing.T) {
	saved := isRoot
	t.Cleanup(func() {
		isRoot = saved
		knownAccounts.Delete(assistantUser)
	})
	isRoot = func() bool { return true }
	// Without root, chown only accepts our own ids.
	knownAccounts.Store(assistantUser, account{uid: uint32(os.Getuid()), gid: uint32(os.Getgid())})

	parent := t.TempDir()
	source := filepath.Join(parent, "source")
	link := filepath.Join(parent, "link")
	if err := os.Mkdir(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(source, link); err != nil {
		t.Fatal(err)
	}
	mode := func() os.FileMode {
		info, err := os.Stat(source)
		if err != nil {
			t.Fatal(err)
		}
		return info.Mode().Perm()
	}

	rt := newRuntime(Config{AdminSocketPath: serveProject(t, link)}, nil)
	if err := rt.letAssistantRead(); err == nil || mode() != 0o700 {
		t.Errorf("a link in place of the tree: %v, mode %o, want an error and no change", err, mode())
	}
	rt = newRuntime(Config{AdminSocketPath: serveProject(t, source)}, nil)
	if err := rt.letAssistantRead(); err != nil || mode() != 0o750 {
		t.Errorf("letAssistantRead: %v, mode %o, want 750", err, mode())
	}

	// An image without the assistant's user has nobody to open the tree to.
	knownAccounts.Delete(assistantUser)
	if err := os.Chmod(source, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := rt.letAssistantRead(); err != nil || mode() != 0o700 {
		t.Errorf("without the user: %v, mode %o, want no change", err, mode())
	}
}
