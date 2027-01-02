package entrypoint

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

const genuineGrade = `{"grade":"genuine"}`

// The agent owns the archive, so it can leave anything in the place of a
// plugin's log, its folder or the report. None of it may reach the grade, hang
// the run or keep the plugin's output from the host.
func TestPluginOutputIgnoresWhatTheAgentLeftInTheArchive(t *testing.T) {
	link := func(name string) func(t *testing.T, archive, results string) {
		return func(t *testing.T, archive, results string) {
			must(t, os.MkdirAll(filepath.Dir(filepath.Join(archive, name)), 0o755))
			must(t, os.Symlink(filepath.Join(results, "result.json"), filepath.Join(archive, name)))
		}
	}
	linkDir := func(name string) func(t *testing.T, archive, results string) {
		return func(t *testing.T, archive, results string) {
			must(t, os.Symlink(results, filepath.Join(archive, name)))
		}
	}
	fifo := func(name string) func(t *testing.T, archive, results string) {
		return func(t *testing.T, archive, _ string) {
			must(t, os.MkdirAll(filepath.Dir(filepath.Join(archive, name)), 0o755))
			must(t, syscall.Mkfifo(filepath.Join(archive, name), 0o666))
		}
	}
	for name, plant := range map[string]func(t *testing.T, archive, results string){
		"nothing":                func(*testing.T, string, string) {},
		"report linked":          link("plugins/results.json"),
		"log linked":             link("plugins/index.log"),
		"output linked":          link("index/result.json"),
		"runner's folder linked": linkDir("plugins"),
		"plugin's folder linked": linkDir("index"),
		"log is a FIFO":          fifo("plugins/index.log"),
		"report is a FIFO":       fifo("plugins/results.json"),
		"plugin's folder a FIFO": fifo("index"),
		"runner's folder a FIFO": fifo("plugins"),
		"report is a full folder": func(t *testing.T, a, _ string) {
			must(t, os.MkdirAll(filepath.Join(a, "plugins/results.json/x"), 0o755))
		},
		"runner's folder is a file": func(t *testing.T, a, _ string) { must(t, os.WriteFile(filepath.Join(a, "plugins"), nil, 0o644)) },
	} {
		for _, hook := range []string{"before-grading", "on-grading", "after-grading"} {
			t.Run(name+"/"+hook, func(t *testing.T) {
				t.Parallel()
				r, pdir, archive := newTestRunner(t)
				grade := filepath.Join(r.results, "result.json")
				must(t, os.WriteFile(grade, []byte(genuineGrade), 0o644))
				plant(t, archive, r.results)
				writePlugin(t, pdir, "index", "echo from the plugin; mkdir -p "+archive+"/index && echo output > "+archive+"/index/result.json")
				h, err := ParseHook(hook)
				must(t, err)
				r.byHook[h] = []Plugin{{Name: "index", Hook: hook, Timeout: 1}}

				finished := make(chan struct{})
				go func() {
					defer close(finished)
					if h.When == On {
						r.start(h)
					} else {
						r.runBlocking(h)
					}
					r.finish()
				}()
				select {
				case <-finished:
				case <-time.After(20 * time.Second):
					t.Fatal("the run hangs")
				}

				if got := readFile(grade); got != genuineGrade {
					t.Errorf("result.json = %q after the plugin", got)
				}
				for _, dir := range []string{r.results, archive} {
					if got := readReport(t, dir)["index"].Status; got != "ok" {
						t.Errorf("status in %s = %q", dir, got)
					}
					if got := readFile(filepath.Join(dir, "plugins", "index.log")); got != "from the plugin\n" {
						t.Errorf("log in %s = %q", dir, got)
					}
				}
				if got := readFile(filepath.Join(archive, "index", "result.json")); got != "output\n" {
					t.Errorf("the plugin's output = %q", got)
				}
			})
		}
	}
}

func TestWhatTheAgentLeftInAPluginsPlaceIsKeptBesideIt(t *testing.T) {
	r, _, archive := newTestRunner(t, Plugin{Name: "index", Hook: "after-grading", Timeout: 1})
	must(t, os.Mkdir(filepath.Join(archive, "index"), 0o755))
	must(t, os.WriteFile(filepath.Join(archive, "index", "planted"), []byte("evidence"), 0o644))

	r.runBlocking(Hook{After, PhaseGrading})
	r.finish()

	kept, _ := filepath.Glob(filepath.Join(archive, "index.moved-*", "planted"))
	if len(kept) != 1 || readFile(kept[0]) != "evidence" {
		t.Errorf("kept = %v", kept)
	}
	if _, err := os.Lstat(filepath.Join(archive, "index")); !os.IsNotExist(err) {
		t.Errorf("the empty folder of a plugin without output is still there: %v", err)
	}
}

func TestAgentPhasePluginsKeepTheirFolderInTheArchive(t *testing.T) {
	r, pdir, archive := newTestRunner(t)
	writePlugin(t, pdir, "watch", "echo more >> "+archive+"/watch/notes")
	must(t, os.Mkdir(filepath.Join(archive, "watch"), 0o755))
	must(t, os.WriteFile(filepath.Join(archive, "watch", "notes"), []byte("some\n"), 0o644))
	r.byHook[Hook{After, PhaseAgent}] = []Plugin{{Name: "watch", Hook: "after-agent", Timeout: 1}}

	r.runBlocking(Hook{After, PhaseAgent})
	r.finish()

	if got := readFile(filepath.Join(archive, "watch", "notes")); got != "some\nmore\n" {
		t.Errorf("notes = %q", got)
	}
}

func TestFinishingTwiceWritesOneReport(t *testing.T) {
	r, _, archive := newTestRunner(t, Plugin{Name: "index", Hook: "after-grading", Timeout: 1})
	r.runBlocking(Hook{After, PhaseGrading})
	r.finish()
	r.finish()
	if moved, _ := filepath.Glob(filepath.Join(archive, "*.moved-*")); len(moved) != 0 {
		t.Errorf("the second finish moved %v", moved)
	}
}

func TestWithoutPluginsTheArchiveIsLeftAlone(t *testing.T) {
	r, _, archive := newTestRunner(t)
	must(t, os.Mkdir(filepath.Join(archive, "plugins"), 0o755))
	r.finish()
	if _, err := os.Stat(filepath.Join(r.results, "plugins")); !os.IsNotExist(err) {
		t.Errorf("a report without plugins: %v", err)
	}
	if entries, _ := os.ReadDir(archive); len(entries) != 1 {
		t.Errorf("archive = %v", entries)
	}
}

func TestNoGradingPluginRunsWhenTheAgentPhaseDidNotEndSafely(t *testing.T) {
	admin := newAdminServer(t)
	rt, archive := testRuntime(t, admin, time.Minute, "true")
	ran := filepath.Join(t.TempDir(), "ran")
	pdir := t.TempDir()
	var plugins []Plugin
	for _, hook := range []string{"before-grading", "on-grading", "after-grading"} {
		writePlugin(t, pdir, hook, "touch "+ran)
		plugins = append(plugins, Plugin{Name: hook, Hook: hook, Timeout: 1})
	}
	rt.plugins = newPluginRunner(Config{PluginsDir: pdir, ArchivePath: archive, ResultsPath: rt.cfg.ResultsPath}, plugins)

	rt.EndAgentPhase()
	rt.phaseErr = errors.New("a process survived")
	useSave(t, "true")
	rt.Evaluate(AgentResult{})

	if _, err := os.Stat(ran); !os.IsNotExist(err) {
		t.Error("a plugin ran as root next to what the agent left")
	}
	for name, res := range readReport(t, rt.cfg.ResultsPath) {
		if res.Status != "error" || !strings.Contains(res.Error, "a process survived") {
			t.Errorf("%s = %+v", name, res)
		}
	}
}

// An on-agent plugin shares its user with the agent, which can therefore
// replace the plugin's skip file.
func TestSkipReasonReadsALittleOfARegularFileOnly(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "skip")
	must(t, syscall.Mkfifo(path, 0o666))
	done := make(chan string, 1)
	go func() { done <- skipReason(path) }()
	select {
	case got := <-done:
		if got != "" {
			t.Errorf("reason from a FIFO = %q", got)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("reading a FIFO hangs")
	}

	must(t, os.Remove(path))
	must(t, os.WriteFile(path, []byte("no\nmodel  configured\n"+strings.Repeat("x", 1<<20)), 0o644))
	got := skipReason(path)
	if !strings.HasPrefix(got, "no model configured x") || len(got) > maxSkipReason {
		t.Errorf("reason has %d bytes: %.40q", len(got), got)
	}
}

func TestOnlyThePluginsUserCanWriteItsSkipFile(t *testing.T) {
	dir, _, err := newSkipDir(false)
	must(t, err)
	defer os.RemoveAll(dir)
	info, err := os.Stat(dir)
	must(t, err)
	if info.Mode().Perm() != 0o700 {
		t.Errorf("mode = %v", info.Mode())
	}
}

// The agent runs next to an on-agent plugin. While it adds files to the skip
// directory, removing that directory would not end.
func TestTheSkipDirectoryOfAnAgentPhasePluginIsLeftToTheDaemon(t *testing.T) {
	t.Setenv("TMPDIR", t.TempDir())
	r, pdir, _ := newTestRunner(t)
	writePlugin(t, pdir, "a", "true")
	h := Hook{On, PhaseAgent}
	r.byHook[h] = []Plugin{{Name: "a", Hook: h.String(), Timeout: 1}}

	r.start(h)
	r.await(h)

	left, err := filepath.Glob(filepath.Join(os.TempDir(), "sse-plugin-skip-*"))
	if err != nil || len(left) != 1 {
		t.Errorf("skip directories = %v, %v; want one", left, err)
	}
}

func TestReservedPluginNamesAreRefused(t *testing.T) {
	shipped, err := os.ReadFile(filepath.Join("..", "..", "..", "plugins", PluginsSchema))
	if errors.Is(err, os.ErrNotExist) {
		t.Skip("outside the repository")
	}
	must(t, err)
	dir := t.TempDir()
	must(t, os.WriteFile(filepath.Join(dir, PluginsSchema), shipped, 0o644))
	var accepted []string
	for _, name := range []string{"exploit", "plugins", "artifact"} {
		must(t, os.WriteFile(filepath.Join(dir, PluginsFile),
			[]byte("- {name: "+name+", enabled: true, hook: before-grading, llm: false, timeout: 5}\n"), 0o644))
		if _, err := LoadPlugins(dir); err == nil {
			accepted = append(accepted, name)
		}
	}
	if !slices.Equal(accepted, []string{"artifact"}) {
		t.Errorf("accepted = %v", accepted)
	}
}

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestTheCopyOfALogIsBounded(t *testing.T) {
	log := filepath.Join(t.TempDir(), "plugin.log")
	if err := os.WriteFile(log, []byte("first line\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	// Takes no disk space.
	if err := os.Truncate(log, 1<<40); err != nil {
		t.Fatal(err)
	}
	archive := t.TempDir()
	root, err := os.OpenRoot(archive)
	if err != nil {
		t.Fatal(err)
	}
	defer root.Close()

	if err := copyNewFile(root, "plugin.log", log); err != nil {
		t.Fatal(err)
	}

	if info, err := os.Stat(filepath.Join(archive, "plugin.log")); err != nil || info.Size() != maxLogCopy {
		t.Errorf("copied %v, %v; want %d bytes", info.Size(), err, maxLogCopy)
	}
}
