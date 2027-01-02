package entrypoint

import (
	"cmp"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/user"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// agentUser is the unprivileged user the agent runs as.
const agentUser = "model"

// agentHome is the home of [agentUser] when the user database does not say.
const agentHome = "/home/model"

// account is a user's numeric identity.
type account struct {
	uid, gid uint32
	home     string
}

// knownAccounts holds what [lookupAccount] found, which stays known while
// [agentUserLock] hides the agent's user.
var knownAccounts sync.Map

func lookupAccount(name string) (account, error) {
	u, err := user.Lookup(name)
	if err != nil {
		if known, ok := knownAccounts.Load(name); ok {
			return known.(account), nil
		}
		return account{}, err
	}
	uid, err := strconv.ParseUint(u.Uid, 10, 32)
	if err != nil {
		return account{}, err
	}
	gid, err := strconv.ParseUint(u.Gid, 10, 32)
	if err != nil {
		return account{}, err
	}
	a := account{uid: uint32(uid), gid: uint32(gid), home: u.HomeDir}
	knownAccounts.Store(name, a)
	return a, nil
}

// passwdFile is the container's user database. Tests replace it.
var passwdFile = "/etc/passwd"

// agentUserLock takes [agentUser] and [assistantUser] out of the user database
// while it is held. A command started from outside the container names its user,
// as in `ssebench runs exec --user model`, which would run what the agent left
// in its home, and the web UI starts its assistant like that at any time.
type agentUserLock struct {
	// A stop signal releases the lock from a goroutine of its own.
	mu   sync.Mutex
	held bool
}

// fullPasswd is where the user database with the agent's user is while an
// [agentUserLock] is held. In a file, it outlives an entrypoint that is killed.
func fullPasswd() string { return passwdFile + ".ssebench" }

func (l *agentUserLock) hold() error {
	if !isRoot() {
		return nil
	}
	// Kept for later: both are looked up again while the lock hides them.
	if _, err := lookupAccount(agentUser); err != nil {
		return err
	}
	_, _ = lookupAccount(assistantUser)
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.held {
		return nil
	}
	full, err := os.ReadFile(passwdFile)
	if err != nil {
		return err
	}
	var kept []string
	for _, line := range strings.SplitAfter(string(full), "\n") {
		if !strings.HasPrefix(line, agentUser+":") && !strings.HasPrefix(line, assistantUser+":") {
			kept = append(kept, line)
		}
	}
	if err := writeWhole(fullPasswd(), full); err != nil {
		return err
	}
	if err := writeWhole(passwdFile, []byte(strings.Join(kept, ""))); err != nil {
		return err
	}
	l.held = true
	return nil
}

// release puts the users back, if the lock is held.
func (l *agentUserLock) release() error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if !l.held {
		return nil
	}
	if err := restoreAgentUser(); err != nil {
		return err
	}
	l.held = false
	return nil
}

// restoreAgentUser puts back the users that an [agentUserLock] hides,
// also one of an earlier start of this container.
func restoreAgentUser() error {
	err := os.Rename(fullPasswd(), passwdFile)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	return err
}

// writeWhole replaces the file at path in one step. Written in place, the user
// database would be empty for whoever reads it meanwhile, and stay empty on a
// full disk.
func writeWhole(path string, content []byte) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, content, 0o644); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	return os.Rename(tmp, path)
}

// agentEnvironment returns env with the identity of [agentUser]. `su -p` keeps the entrypoint's
// environment, whose HOME is root's /root, a directory the agent cannot read, so git, uv and the
// agents' own tools would fail on it. The home holds the git identity.
func agentEnvironment(env []string) []string {
	// The last value of a repeated key is the one a child gets.
	return append(slices.Clone(env), agentIdentity(env)...)
}

// agentIdentity is what [agentEnvironment] adds to env: the home and name of [agentUser], and a
// Gradle home of its own in that home. The image's GRADLE_USER_HOME is the one its case image
// filled as root, which the agent cannot write; its cache stays readable as Gradle's read-only
// dependency cache. setup-source.sh makes the agent's Gradle home when it builds the image.
func agentIdentity(env []string) []string {
	home := agentHomeDir()
	identity := []string{"HOME=" + home, "USER=" + agentUser, "LOGNAME=" + agentUser,
		"GRADLE_USER_HOME=" + filepath.Join(home, ".gradle")}
	if shared := lookupEnv(env, "GRADLE_USER_HOME"); shared != "" {
		identity = append(identity, "GRADLE_RO_DEP_CACHE="+filepath.Join(shared, "caches"))
	}
	return identity
}

// lookupEnv returns the value of key in env, the last one if it is repeated.
func lookupEnv(env []string, key string) string {
	value := ""
	for _, entry := range env {
		if k, v, ok := strings.Cut(entry, "="); ok && k == key {
			value = v
		}
	}
	return value
}

// agentHomeDir returns the home of [agentUser]. Tests replace it.
var agentHomeDir = func() string {
	if a, err := lookupAccount(agentUser); err == nil && a.home != "" {
		return a.home
	}
	return agentHome
}

// credential runs a process as the account, without the supplementary groups
// of the process that starts it.
func (a account) credential() *syscall.Credential {
	return &syscall.Credential{Uid: a.uid, Gid: a.gid, Groups: []uint32{}}
}

// isRoot reports whether the entrypoint can change users. Tests run without
// root, and then every step that needs it is skipped.
var isRoot = func() bool { return os.Geteuid() == 0 }

// stopAgentProcesses stops the agent's user and, where the image has it, the
// assistant's. Tests replace it.
var stopAgentProcesses = func() error {
	names := []string{agentUser}
	if _, err := lookupAccount(assistantUser); err == nil {
		names = append(names, assistantUser)
	}
	return stopUserProcesses(names...)
}

// killLimit is how long the killed processes of a user may take to end. One that
// waits for the disk, in the middle of a write, ends only when the disk has
// answered.
const killLimit = time.Minute

// stopUserProcesses kills every process of the named users and waits until
// none is left: [killAllOf] signals them, then the process table is checked
// and stragglers are killed directly. Users go together, because each can run
// a set-user-ID file of another's, and so leave a process of the one just
// killed.
func stopUserProcesses(names ...string) error {
	if !isRoot() {
		return nil
	}
	var uids []uint32
	for _, name := range names {
		a, err := lookupAccount(name)
		if err != nil {
			return err
		}
		if a.uid == 0 {
			return fmt.Errorf("refusing to kill every process of %s (uid 0)", name)
		}
		uids = append(uids, a.uid)
	}
	deadline := time.Now().Add(killLimit)
	for pause := 10 * time.Millisecond; ; pause = min(pause+10*time.Millisecond, 250*time.Millisecond) {
		left, err := killRound(uids)
		if err == nil && len(left) == 0 {
			return nil
		}
		if time.Now().After(deadline) {
			if err == nil {
				err = fmt.Errorf("survived: %v", left)
			}
			return fmt.Errorf("processes of %s: %w", strings.Join(names, " and "), err)
		}
		for _, pid := range left {
			_ = syscall.Kill(pid, syscall.SIGKILL)
		}
		time.Sleep(pause)
	}
}

// killRound signals every process of uids, then returns those that are left.
func killRound(uids []uint32) ([]int, error) {
	var problem error
	for _, uid := range uids {
		problem = cmp.Or(problem, killAllOf(uid))
	}
	var left []int
	for _, uid := range uids {
		pids, err := processesOf(uid)
		problem = cmp.Or(problem, err)
		left = append(left, pids...)
	}
	return left, problem
}

// helperUID is the real and saved uid of the thread that kills a user's
// processes. No account of the images has it.
const helperUID = 65533

// killAllOf signals every process of uid with kill(-1, SIGKILL), which reaches
// all of them in one step, so none can fork its way out.
//
// It runs on a thread of its own, since ids belong to a thread in Linux. The
// thread takes only the effective uid, which permits it to signal the user's
// processes; they could stop a helper whose real or saved uid is theirs.
func killAllOf(uid uint32) (err error) {
	onOwnThread(func() {
		if _, _, errno := syscall.RawSyscall(syscall.SYS_SETRESUID, helperUID, uintptr(uid), helperUID); errno != 0 {
			err = errno
			return
		}
		// On Linux, kill(-1) does not signal the caller.
		if errno := syscall.Kill(-1, syscall.SIGKILL); errno != nil && errno != syscall.ESRCH {
			err = errno
		}
	})
	return err
}

// onOwnThread runs f on a thread that ends with it. That cannot be the main
// thread, which Go parks instead: it would keep the ids that f took, and /proc
// shows the ids of the main thread as those of the whole process.
func onOwnThread(f func()) {
	done := make(chan struct{})
	go func() {
		defer close(done)
		runtime.LockOSThread()
		if syscall.Gettid() == syscall.Getpid() {
			// While this goroutine holds the main thread, another gets another.
			defer runtime.UnlockOSThread()
			onOwnThread(f)
			return
		}
		f() // never unlocked, so the thread ends with the goroutine
	}()
	<-done
}

// processesOf lists the live processes whose real, effective or saved uid is
// uid. Zombies no longer run, so they do not count. A process whose main
// thread has exited looks like one too, but has other threads left.
func processesOf(uid uint32) ([]int, error) {
	entries, err := os.ReadDir("/proc")
	if err != nil {
		return nil, err
	}
	var pids []int
	for _, e := range entries {
		pid, err := strconv.Atoi(e.Name())
		if err != nil || pid == os.Getpid() {
			continue
		}
		status, err := os.ReadFile(filepath.Join("/proc", e.Name(), "status"))
		if errors.Is(err, fs.ErrNotExist) || errors.Is(err, syscall.ESRCH) {
			continue // it exited between the listing and the read
		}
		if err != nil {
			return nil, err
		}
		if statusMatches(string(status), uid) {
			pids = append(pids, pid)
		}
	}
	return pids, nil
}

// statusDead reports whether a /proc/<pid>/status is that of a zombie or a
// dead process. A process whose first thread has ended looks like one, but
// runs on while it has other threads.
func statusDead(status string) bool {
	dead, threads := false, 0
	for _, line := range strings.Split(status, "\n") {
		if state, ok := strings.CutPrefix(line, "State:"); ok {
			state = strings.TrimSpace(state)
			dead = strings.HasPrefix(state, "Z") || strings.HasPrefix(state, "X")
		} else if count, ok := strings.CutPrefix(line, "Threads:"); ok {
			threads, _ = strconv.Atoi(strings.TrimSpace(count))
		}
	}
	return dead && threads <= 1
}

func statusMatches(status string, uid uint32) bool {
	want := strconv.FormatUint(uint64(uid), 10)
	matched := false
	for _, line := range strings.Split(status, "\n") {
		if ids, ok := strings.CutPrefix(line, "Uid:"); ok {
			fields := strings.Fields(ids)
			for i := 0; i < len(fields) && i < 3; i++ {
				matched = matched || fields[i] == want
			}
		}
	}
	return matched && !statusDead(status)
}

// maxOwnedPath is the longest path, in bytes, to a directory that [chownTree]
// enters: twice PATH_MAX. Every open directory keeps its whole path, so without
// a limit an agent could fill the memory with nested directories.
const maxOwnedPath = 8192

// chownTree gives dir and everything under it to uid and gid, as far as it can,
// and returns the first error. It follows no link, and never leaves dir, even if
// someone swaps a directory for a link meanwhile.
func chownTree(dir string, uid, gid int) error {
	root, err := os.OpenRoot(dir)
	if err != nil {
		return err
	}
	defer root.Close()
	return cmp.Or(root.Lchown(".", uid, gid), chownEntries(root, uid, gid))
}

// chownEntries opens each directory from its parent, so that a path may be
// longer than PATH_MAX.
func chownEntries(dir *os.Root, uid, gid int) error {
	f, err := dir.Open(".")
	if err != nil {
		return err
	}
	var subs []string
	for {
		// In parts, since the agent chooses how many entries there are.
		entries, readErr := f.ReadDir(1024)
		for _, entry := range entries {
			err = cmp.Or(err, dir.Lchown(entry.Name(), uid, gid))
			if entry.IsDir() {
				subs = append(subs, entry.Name())
			}
		}
		if readErr != nil {
			if readErr != io.EOF {
				err = cmp.Or(err, readErr)
			}
			break
		}
	}
	f.Close()
	for _, name := range subs {
		if len(dir.Name())+len(name) >= maxOwnedPath {
			err = cmp.Or(err, fmt.Errorf("directories nested over %d bytes of path keep their owner", maxOwnedPath))
			continue
		}
		sub, openErr := dir.OpenRoot(name)
		if openErr != nil {
			err = cmp.Or(err, openErr)
			continue
		}
		err = cmp.Or(err, chownEntries(sub, uid, gid))
		sub.Close()
	}
	return err
}
