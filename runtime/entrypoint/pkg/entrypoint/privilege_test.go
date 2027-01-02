package entrypoint

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
)

func TestStatusMatchesRealEffectiveAndSavedUID(t *testing.T) {
	status := func(state, uids string) string {
		return "Name:\tbash\nState:\t" + state + "\nUid:\t" + uids + "\nGid:\t0\t0\t0\t0\n"
	}
	for _, tc := range []struct {
		status string
		want   bool
	}{
		{status("S (sleeping)", "1000\t1000\t1000\t1000"), true},
		{status("R (running)", "1000\t0\t0\t0"), true},
		{status("S (sleeping)", "0\t0\t1000\t0"), true},
		{status("S (sleeping)", "0\t0\t0\t1000"), false},
		{status("Z (zombie)", "1000\t1000\t1000\t1000"), false},
		{status("Z (zombie)", "1000\t1000\t1000\t1000") + "Threads:\t1\n", false},
		{status("Z (zombie)", "1000\t1000\t1000\t1000") + "Threads:\t2\n", true},
		{status("S (sleeping)", "10000\t10000\t10000\t10000"), false},
		{"Name:\tx\n", false},
	} {
		if got := statusMatches(tc.status, 1000); got != tc.want {
			t.Errorf("statusMatches(%q) = %v, want %v", tc.status, got, tc.want)
		}
	}
}

func TestProcessesOfListsChildren(t *testing.T) {
	child := exec.Command("sleep", "30")
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = child.Process.Kill(); _ = child.Wait() }()
	pids, err := processesOf(uint32(os.Getuid()))
	if err != nil {
		t.Fatal(err)
	}
	if !slices.Contains(pids, child.Process.Pid) || slices.Contains(pids, os.Getpid()) {
		t.Errorf("processesOf = %v, want the child %d and not ourselves", pids, child.Process.Pid)
	}
}

func TestStopUserProcessesNeedsRoot(t *testing.T) {
	saved := isRoot
	t.Cleanup(func() { isRoot = saved })
	isRoot = func() bool { return false }
	if err := stopUserProcesses("no-such-user"); err != nil {
		t.Errorf("without root: %v, want a no-op", err)
	}
	isRoot = func() bool { return true }
	if err := stopUserProcesses("no-such-user"); err == nil {
		t.Error("an unknown user was accepted")
	}
}

func TestAgentUserLockHidesTheUserAndPutsItBack(t *testing.T) {
	savedRoot, savedFile := isRoot, passwdFile
	t.Cleanup(func() {
		isRoot, passwdFile = savedRoot, savedFile
		knownAccounts.Delete(agentUser)
	})
	isRoot = func() bool { return true }
	passwdFile = filepath.Join(t.TempDir(), "passwd")
	before := "root:x:0:0:root:/root:/bin/bash\nmodel:x:1000:1000::/home/model:/bin/bash\nmodels:x:1001:1001::/:/bin/sh\nsse-assistant:x:998:998::/home/sse-assistant:/bin/sh\n"
	if err := os.WriteFile(passwdFile, []byte(before), 0o644); err != nil {
		t.Fatal(err)
	}
	want := account{uid: 1000, gid: 1000, home: "/home/model"}
	knownAccounts.Store(agentUser, want)

	var lock agentUserLock
	if err := lock.hold(); err != nil {
		t.Fatal(err)
	}
	locked, _ := os.ReadFile(passwdFile)
	if got := string(locked); got != "root:x:0:0:root:/root:/bin/bash\nmodels:x:1001:1001::/:/bin/sh\n" {
		t.Errorf("locked user database = %q", got)
	}
	if got, err := lookupAccount(agentUser); err != nil || got != want {
		t.Errorf("lookupAccount while locked = %v, %v, want %v", got, err, want)
	}
	if err := lock.release(); err != nil {
		t.Fatal(err)
	}
	if after, _ := os.ReadFile(passwdFile); string(after) != before {
		t.Errorf("unlocked user database = %q, want %q", after, before)
	}

	// An entrypoint that is killed while it holds the lock leaves it to the next start of the container.
	if err := lock.hold(); err != nil {
		t.Fatal(err)
	}
	for range 2 {
		if err := restoreAgentUser(); err != nil {
			t.Fatal(err)
		}
		if after, _ := os.ReadFile(passwdFile); string(after) != before {
			t.Errorf("user database after a new start = %q, want %q", after, before)
		}
	}
}

func TestOnOwnThreadNeverTakesTheMainThread(t *testing.T) {
	var onMain, runs atomic.Int32
	for range 200 {
		var wg sync.WaitGroup
		for range 8 {
			wg.Go(func() {
				onOwnThread(func() {
					runs.Add(1)
					if syscall.Gettid() == syscall.Getpid() {
						onMain.Add(1)
					}
				})
			})
		}
		wg.Wait()
	}
	if onMain.Load() != 0 || runs.Load() != 1600 {
		t.Errorf("%d of %d runs were on the main thread, want none of 1600", onMain.Load(), runs.Load())
	}
}

func TestReturnArchiveRestoresTheOwnerWithoutFollowingLinks(t *testing.T) {
	archive := t.TempDir()
	outside := filepath.Join(t.TempDir(), "outside")
	if err := os.WriteFile(outside, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(archive, "sub"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(outside, filepath.Join(archive, "sub", "link")); err != nil {
		t.Fatal(err)
	}
	rt := newRuntime(Config{ArchivePath: archive, ResultsPath: t.TempDir()}, []string{"true"})
	// Without root, chown only accepts our own ids, and in a user namespace only
	// the groups it maps. A supplementary group differs from the one the files
	// already have, so the change shows.
	probe := filepath.Join(t.TempDir(), "probe")
	if err := os.WriteFile(probe, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	groups, err := os.Getgroups()
	if err != nil {
		t.Fatal(err)
	}
	gid := -1
	for _, g := range groups {
		if g != os.Getgid() && os.Chown(probe, -1, g) == nil {
			gid = g
			break
		}
	}
	if gid < 0 {
		t.Skip("no supplementary group that a file can be given to")
	}
	rt.archiveOwner = &[2]int{os.Getuid(), gid}
	rt.returnArchive()
	for _, p := range []string{archive, filepath.Join(archive, "sub"), filepath.Join(archive, "sub", "link")} {
		info, err := os.Lstat(p)
		if err != nil {
			t.Fatal(err)
		}
		if st := info.Sys().(*syscall.Stat_t); int(st.Gid) != gid {
			t.Errorf("%s in group %d, want %d", p, st.Gid, gid)
		}
	}
	info, err := os.Stat(outside)
	if err != nil {
		t.Fatal(err)
	}
	if st := info.Sys().(*syscall.Stat_t); int(st.Gid) == gid {
		t.Error("the link was followed")
	}
}

// nest makes depth directories with names of nameLen bytes, each in the one before.
func nest(t *testing.T, top string, depth, nameLen int) {
	t.Helper()
	dir, err := os.OpenRoot(top)
	if err != nil {
		t.Fatal(err)
	}
	name := strings.Repeat("d", nameLen)
	for range depth {
		if err := dir.Mkdir(name, 0o755); err != nil {
			t.Fatal(err)
		}
		sub, err := dir.OpenRoot(name)
		if err != nil {
			t.Fatal(err)
		}
		dir.Close()
		dir = sub
	}
	dir.Close()
}

func TestChownTreeGetsPastWhatIsTooDeepForAPath(t *testing.T) {
	top := t.TempDir()
	// Longer in all than PATH_MAX, 4096 bytes.
	nest(t, top, 30, 200)

	// Without root, chown only accepts our own ids.
	if err := chownTree(top, os.Getuid(), os.Getgid()); err != nil {
		t.Error(err)
	}
	if err := chownTree(filepath.Join(top, "missing"), os.Getuid(), os.Getgid()); err == nil {
		t.Error("a missing directory was accepted")
	}
}

func TestChownTreeTakesLittleMemoryForNestedDirectories(t *testing.T) {
	top := t.TempDir()
	nest(t, top, 1000, 255)
	var before, after runtime.MemStats
	runtime.ReadMemStats(&before)

	err := chownTree(top, os.Getuid(), os.Getgid())

	runtime.ReadMemStats(&after)
	if err == nil || !strings.Contains(err.Error(), "keep their owner") {
		t.Errorf("err = %v, want one that names the limit", err)
	}
	if used := after.TotalAlloc - before.TotalAlloc; used > 16<<20 {
		t.Errorf("allocated %d MiB", used>>20)
	}
}

func TestSetupArchiveLeavesTheArchiveAloneWhenTheModeDoesNotWriteIt(t *testing.T) {
	archive := t.TempDir()
	results := filepath.Join(t.TempDir(), "results")
	cfg := Config{ArchivePath: archive, ResultsPath: results, AgentWritesArchive: false}
	rt := newRuntime(cfg, []string{"true"})
	if err := os.Chmod(archive, 0o700); err != nil {
		t.Fatal(err)
	}

	if err := rt.setupArchive(); err != nil {
		t.Fatal(err)
	}

	// The results directory is created and world-readable but not world-writable.
	info, err := os.Stat(results)
	if err != nil || info.Mode().Perm()&0o022 != 0 {
		t.Errorf("results mode = %v, %v; want no group/other write", info.Mode().Perm(), err)
	}
	// The archive is untouched: the mode said the agent does not write it.
	if info, err := os.Stat(archive); err != nil || info.Mode().Perm() != 0o700 {
		t.Errorf("archive mode = %v, %v; want it left at 0700", info.Mode().Perm(), err)
	}
	if rt.archiveOwner != nil {
		t.Error("archiveOwner recorded for a mode that does not write the archive")
	}
}

func TestSetupArchiveCreatesAMissingArchive(t *testing.T) {
	for _, agentWrites := range []bool{true, false} {
		archive := filepath.Join(t.TempDir(), "missing", "archive")
		cfg := Config{ArchivePath: archive, ResultsPath: filepath.Join(t.TempDir(), "results"), AgentWritesArchive: agentWrites}
		rt := newRuntime(cfg, []string{"true"})

		if err := rt.setupArchive(); err != nil {
			t.Fatalf("AgentWritesArchive=%v: %v", agentWrites, err)
		}

		if info, err := os.Stat(archive); err != nil || !info.IsDir() || info.Mode().Perm() != 0o755 {
			t.Errorf("AgentWritesArchive=%v: archive = %v, %v; want a 0755 directory", agentWrites, info, err)
		}
	}
}
