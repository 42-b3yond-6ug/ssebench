package entrypoint

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"
)

// pluginResult records how one plugin run ended, for the run's plugin report.
type pluginResult struct {
	Name     string  `json:"name"`
	Hook     string  `json:"hook"`
	Status   string  `json:"status"` // "ok", "skipped", "failed", "timeout" or "error"
	ExitCode int     `json:"exit_code"`
	Duration float64 `json:"duration_seconds"`
	Started  bool    `json:"started"`
	Error    string  `json:"error,omitempty"`
	// Reason is why a plugin that chose not to run ended "skipped".
	Reason string `json:"reason,omitempty"`
}

// pluginsDir holds the plugin logs and the report: in the results directory,
// which the agent cannot reach, and as a copy in the archive.
const pluginsDir = "plugins"

// maxSkipReason bounds what is read of the reason a plugin gives for skipping.
const maxSkipReason = 4096

// pluginRunner runs the enabled plugins at their hooks. A plugin never affects
// the grade or the run's exit status: its outcome is only logged and recorded.
//
// Which user a plugin runs as follows the integrity model: a plugin hooked to
// the agent phase runs as the unprivileged "model" user, so it can reach no
// more than the agent can (never the root-only task files or the admin socket),
// and a plugin hooked to grading runs as root, next to the evaluator, once the
// agent has exited. See docs/concepts/plugins-and-hooks.md.
//
// The agent owns the archive until the agent phase ends, and what it left there
// stays, so the runner opens nothing in it by path: its logs and its report go
// to the results directory, and a plugin that runs as root gets a new folder in
// the archive (see [claimFolder]).
type pluginRunner struct {
	dir     string
	archive string
	results string
	logDir  string

	byHook map[Hook][]Plugin

	mu      sync.Mutex
	running []*inflight
	// modelEnd is when the last plugin that got the model's key ended.
	modelEnd time.Time
	ended    []pluginResult
	// reported is how many of ended the last report had.
	reported int

	// claim makes the archive's plugins folder, with claimErr as its outcome.
	claim    sync.Once
	claimErr error
}

// inflight is a plugin started at an "on" hook, awaited before the container
// exits.
type inflight struct {
	plugin Plugin
	hook   Hook
	done   chan pluginResult
}

// modelUsedUntil returns when the last plugin that got the model's key ended,
// or the zero time if none ran.
func (r *pluginRunner) modelUsedUntil() time.Time {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.modelEnd
}

// pluginTimeLimit is the time a plugin may run. Tests replace it to use
// sub-minute limits the schema does not allow in a real config.
var pluginTimeLimit = func(p Plugin) time.Duration { return p.TimeLimit() }

// pluginCommand builds the command that runs a plugin's run.sh. asModel selects
// the unprivileged "model" user. Tests replace it because they run without root.
var pluginCommand = func(asModel bool, dir, script string) *exec.Cmd {
	cmdline := fmt.Sprintf("cd %q && exec %q", dir, script)
	if asModel {
		return exec.Command("su", "-p", "-s", "/bin/bash", "model", "-c", cmdline)
	}
	return exec.Command("/bin/bash", "-c", cmdline)
}

// newPluginRunner builds a runner for the selected plugins, grouped by hook.
func newPluginRunner(cfg Config, selected []Plugin) *pluginRunner {
	r := &pluginRunner{
		dir:     cfg.PluginsDir,
		archive: cfg.ArchivePath,
		results: cfg.ResultsPath,
		logDir:  filepath.Join(cfg.ResultsPath, pluginsDir),
		byHook:  map[Hook][]Plugin{},
	}
	for _, p := range selected {
		h, err := ParseHook(p.Hook)
		if err != nil {
			// LoadPlugins validated the hook against the schema; a parse error
			// here is a programming error, not a config one.
			logger.Error("Skipping plugin with invalid hook", "plugin", p.Name, "hook", p.Hook, "err", err)
			continue
		}
		r.byHook[h] = append(r.byHook[h], p)
	}
	return r
}

// runBlocking runs every plugin at a "before" or "after" hook in parallel and
// waits for all of them, each bounded by its own timeout.
func (r *pluginRunner) runBlocking(h Hook) {
	plugins := r.byHook[h]
	if len(plugins) == 0 {
		return
	}
	logger.Info("Running plugins", "hook", h.String(), "count", len(plugins))
	var wg sync.WaitGroup
	for _, p := range plugins {
		wg.Add(1)
		go func(p Plugin) {
			defer wg.Done()
			r.record(r.run(p, h))
		}(p)
	}
	wg.Wait()
}

// start launches every plugin at an "on" hook without waiting. finish awaits
// them before the container exits.
func (r *pluginRunner) start(h Hook) {
	plugins := r.byHook[h]
	if len(plugins) == 0 {
		return
	}
	logger.Info("Starting plugins alongside phase", "hook", h.String(), "count", len(plugins))
	for _, p := range plugins {
		f := &inflight{plugin: p, hook: h, done: make(chan pluginResult, 1)}
		r.mu.Lock()
		r.running = append(r.running, f)
		r.mu.Unlock()
		go func(p Plugin) {
			f.done <- r.run(p, h)
		}(p)
	}
}

// await waits for the "on" plugins started at h, each bounded by its timeout,
// and records their outcome. The runtime calls it when h's phase ends: an
// on-agent plugin runs as model, so it must be gone before the agent phase
// ends and the reference patch unlocks, or it could change the source that
// grading reads.
func (r *pluginRunner) await(h Hook) {
	r.mu.Lock()
	var mine, rest []*inflight
	for _, f := range r.running {
		if f.hook == h {
			mine = append(mine, f)
		} else {
			rest = append(rest, f)
		}
	}
	r.running = rest
	r.mu.Unlock()

	for _, f := range mine {
		r.record(<-f.done)
	}
}

// refuse records every plugin at the hooks of phase as one that could not run.
func (r *pluginRunner) refuse(phase Phase, reason error) {
	for _, w := range []When{Before, On, After} {
		h := Hook{When: w, Phase: phase}
		for _, p := range r.byHook[h] {
			logger.Warn("Plugin not run", "plugin", p.Name, "err", reason)
			r.record(pluginResult{Name: p.Name, Hook: h.String(), Status: "error", Error: reason.Error()})
		}
	}
}

// finish waits for every "on" plugin still running (each already bounded by its
// timeout) and records its outcome, then writes the plugin report. The
// entrypoint calls it again on its way out; without a new outcome, that does
// nothing.
func (r *pluginRunner) finish() {
	r.mu.Lock()
	running := r.running
	r.running = nil
	r.mu.Unlock()

	for _, f := range running {
		r.record(<-f.done)
	}

	r.mu.Lock()
	ended := append([]pluginResult(nil), r.ended...)
	news := len(ended) > r.reported
	r.reported = len(ended)
	r.mu.Unlock()
	if !news {
		return
	}
	r.writeReport(ended)
	if err := r.copyToArchive(); err != nil {
		logger.Warn("Failed to copy the plugin logs to the archive", "err", err)
	}
	// The host user must be able to delete what root and model wrote.
	giveToOwnerOf(r.results, r.logDir)
	giveToOwnerOf(r.archive, r.archive)
}

// giveToOwnerOf gives tree and everything under it to the owner of dir.
func giveToOwnerOf(dir, tree string) {
	info, err := os.Stat(dir)
	if err != nil {
		return
	}
	st, ok := info.Sys().(*syscall.Stat_t)
	if !ok {
		return
	}
	if err := chownTree(tree, int(st.Uid), int(st.Gid)); err != nil {
		logger.Warn("Failed to give plugin output to its owner", "dir", tree, "err", err)
	}
}

// claimFolder makes name in the archive a new, empty folder of the
// entrypoint's user, so that a plugin that runs as root can write into it by
// path. Whatever the agent left under that name, such as a link to the grade,
// is renamed: never followed, and kept for whoever looks into the run. The
// agent's processes must be gone, since the archive itself is not root's.
func claimFolder(archive, name string) error {
	top, err := os.OpenRoot(archive)
	if err != nil {
		return err
	}
	defer top.Close()
	if _, err := top.Lstat(name); err == nil {
		aside := name + ".moved-" + strings.ToLower(rand.Text()[:8])
		if err := top.Rename(name, aside); err != nil {
			return err
		}
		logger.Warn("Moved what was in the place of plugin output", "name", name, "to", aside)
	} else if !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	if err := top.Mkdir(name, 0o755); err != nil {
		return err
	}
	return settleDir(top, name, 0o755, -1, -1)
}

// claimLogFolder claims the archive's plugins folder once: before the first
// plugin that runs as root, so that one which lists the archive sees the names
// that stay, or else before the copy.
func (r *pluginRunner) claimLogFolder() error {
	r.claim.Do(func() { r.claimErr = claimFolder(r.archive, pluginsDir) })
	return r.claimErr
}

// copyToArchive copies the plugin logs and the report into the archive's
// plugins folder, where readers of earlier versions look for them.
func (r *pluginRunner) copyToArchive() error {
	entries, err := os.ReadDir(r.logDir)
	if err != nil {
		return err
	}
	if err := r.claimLogFolder(); err != nil {
		return err
	}
	root, err := os.OpenRoot(r.archive)
	if err != nil {
		return err
	}
	defer root.Close()
	for _, entry := range entries {
		if err := copyNewFile(root, filepath.Join(pluginsDir, entry.Name()), filepath.Join(r.logDir, entry.Name())); err != nil {
			return err
		}
	}
	return nil
}

// maxLogCopy bounds the copy of a log. A plugin that runs as the agent's user
// can run what the agent wrote, and that can make the log a sparse file of any
// size, which takes disk space only in the copy.
const maxLogCopy = 64 << 20

// copyNewFile copies the file source, up to maxLogCopy, to a new file name in
// root, in the place of one that is there.
func copyNewFile(root *os.Root, name, source string) error {
	in, err := os.Open(source)
	if err != nil {
		return err
	}
	defer in.Close()
	if err := root.Remove(name); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	out, err := root.OpenFile(name, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0o644)
	if err != nil {
		return err
	}
	if _, err := io.CopyN(out, in, maxLogCopy); err != nil && err != io.EOF {
		out.Close()
		return err
	}
	return out.Close()
}

// run executes one plugin's run.sh and returns its outcome. It never returns an
// error to the caller: a failure is captured in the result.
func (r *pluginRunner) run(p Plugin, h Hook) pluginResult {
	res := pluginResult{Name: p.Name, Hook: h.String()}

	script, err := runScript(r.dir, p)
	if err != nil {
		logger.Warn("Plugin not runnable", "plugin", p.Name, "err", err)
		res.Status = "error"
		res.Error = err.Error()
		return res
	}

	if err := os.MkdirAll(r.logDir, 0o755); err != nil {
		logger.Warn("Failed to create plugin log directory", "err", err)
	}
	logPath := filepath.Join(r.logDir, p.Name+".log")
	logFile, _, err := openLog(logPath)
	if err != nil {
		logger.Warn("Failed to open plugin log", "plugin", p.Name, "err", err)
		res.Status = "error"
		res.Error = err.Error()
		return res
	}
	defer logFile.Close()

	asModel := h.Phase == PhaseAgent
	skipDir, skipFile, err := newSkipDir(asModel)
	if err != nil {
		logger.Warn("Failed to create plugin skip directory", "plugin", p.Name, "err", err)
		res.Status = "error"
		res.Error = err.Error()
		return res
	}
	if !asModel {
		// Next to a plugin of the agent phase, the agent could add files for as
		// long as this removes them; the daemon removes those directories when
		// it ends the phase.
		defer os.RemoveAll(skipDir)
		if err := errors.Join(r.claimLogFolder(), claimFolder(r.archive, p.Name)); err != nil {
			logger.Warn("Failed to make the plugin's folder in the archive", "plugin", p.Name, "err", err)
			res.Status = "error"
			res.Error = err.Error()
			return res
		}
		// Removes nothing but an empty folder.
		defer os.Remove(filepath.Join(r.archive, p.Name))
	}

	cmd := pluginCommand(asModel, filepath.Join(r.dir, p.Name), script)
	cmd.Stdout = logFile
	cmd.Stderr = logFile
	cmd.Env = append(r.pluginEnv(p), "SSE_PLUGIN_SKIP_FILE="+skipFile)
	if asModel {
		cmd.Env = agentEnvironment(cmd.Env)
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}

	logger.Info("Plugin start", "plugin", p.Name, "hook", h.String(), "user", pluginUser(asModel), "timeout_min", p.Timeout)
	start := time.Now()
	if err := cmd.Start(); err != nil {
		logger.Warn("Failed to start plugin", "plugin", p.Name, "err", err)
		res.Status = "error"
		res.Error = err.Error()
		return res
	}
	res.Started = true
	if p.LLM {
		defer func() {
			r.mu.Lock()
			r.modelEnd = time.Now()
			r.mu.Unlock()
		}()
	}

	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()

	select {
	case err := <-done:
		res.Duration = time.Since(start).Seconds()
		if err == nil {
			if reason := skipReason(skipFile); reason != "" {
				res.Status = "skipped"
				res.Reason = reason
				logger.Warn("Plugin skipped", "plugin", p.Name, "reason", reason)
			} else {
				res.Status = "ok"
				logger.Info("Plugin finished", "plugin", p.Name, "seconds", int(res.Duration))
			}
		} else {
			res.Status = "failed"
			res.ExitCode = exitCode(err)
			res.Error = err.Error()
			logger.Warn("Plugin failed", "plugin", p.Name, "exit", res.ExitCode, "err", err)
		}
	case <-time.After(pluginTimeLimit(p)):
		killGroup(cmd)
		<-done
		res.Duration = time.Since(start).Seconds()
		res.Status = "timeout"
		res.ExitCode = 124
		logger.Warn("Plugin timed out", "plugin", p.Name, "timeout_min", p.Timeout)
	}
	return res
}

// newSkipDir creates the directory of the file through which a plugin reports
// that it chose not to run, and returns it with the file's path. Only the user
// the plugin runs as can write there, so nobody else can leave a link for root
// to write through.
func newSkipDir(asModel bool) (dir, file string, err error) {
	dir, err = os.MkdirTemp("", "sse-plugin-skip-")
	if err != nil {
		return "", "", err
	}
	if asModel && isRoot() {
		agent, err := lookupAccount(agentUser)
		if err == nil {
			err = os.Chown(dir, int(agent.uid), int(agent.gid))
		}
		if err != nil {
			os.RemoveAll(dir)
			return "", "", err
		}
	}
	return dir, filepath.Join(dir, "skip"), nil
}

// skipReason returns what a plugin wrote to its skip file, on one line, or ""
// when it wrote nothing. Next to a plugin that runs as model, the agent can
// replace the file, so anything but a regular file is ignored.
func skipReason(path string) string {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return ""
	}
	defer f.Close()
	if info, err := f.Stat(); err != nil || !info.Mode().IsRegular() {
		return ""
	}
	data, err := io.ReadAll(io.LimitReader(f, maxSkipReason))
	if err != nil {
		return ""
	}
	return strings.Join(strings.Fields(string(data)), " ")
}

// pluginEnv builds a plugin's environment. It starts from the entrypoint's own
// environment, which carries SSE_ARCHIVE, SSE_DIFFICULTY, TIMEOUT and the
// daemon socket, and removes the LLM variables unless the plugin declares
// llm: true, so a plugin gets the run's key only when it needs it.
func (r *pluginRunner) pluginEnv(p Plugin) []string {
	env := os.Environ()
	if !p.LLM {
		env = withoutKeys(env, "SSE_API_KEY", "SSE_BASE_URL", "SSE_MODEL_NAME")
	}
	env = append(env,
		"SSE_PLUGIN_NAME="+p.Name,
		"SSE_PLUGIN_HOOK="+p.Hook,
	)
	return env
}

func (r *pluginRunner) record(res pluginResult) {
	r.mu.Lock()
	r.ended = append(r.ended, res)
	r.mu.Unlock()
}

// writeReport writes the outcome of every plugin to plugins/results.json in the
// results directory, where `ssebench run` reads it.
func (r *pluginRunner) writeReport(results []pluginResult) {
	if err := os.MkdirAll(r.logDir, 0o755); err != nil {
		logger.Warn("Failed to create plugin log directory", "err", err)
		return
	}
	data, err := json.MarshalIndent(results, "", "  ")
	if err != nil {
		logger.Warn("Failed to encode plugin report", "err", err)
		return
	}
	if err := os.WriteFile(filepath.Join(r.logDir, "results.json"), append(data, '\n'), 0o644); err != nil {
		logger.Warn("Failed to write plugin report", "err", err)
	}
}

// exitCode returns the exit status of a failed [exec.Cmd.Wait], or 1 when the
// error is not an exit status.
func exitCode(err error) int {
	if ee, ok := err.(*exec.ExitError); ok {
		return ee.ExitCode()
	}
	return 1
}

// killGroup SIGKILLs a command's whole process group, so a plugin that spawned
// children (a shell, uv, a server) is stopped with it.
func killGroup(cmd *exec.Cmd) {
	if cmd.Process == nil {
		return
	}
	if pgid, err := syscall.Getpgid(cmd.Process.Pid); err == nil {
		_ = syscall.Kill(-pgid, syscall.SIGKILL)
	}
	_ = cmd.Process.Kill()
}

func pluginUser(asModel bool) string {
	if asModel {
		return "model"
	}
	return "root"
}

func withoutKeys(env []string, keys ...string) []string {
	drop := map[string]bool{}
	for _, k := range keys {
		drop[k] = true
	}
	out := env[:0:0]
	for _, e := range env {
		if k, _, ok := strings.Cut(e, "="); ok && drop[k] {
			continue
		}
		out = append(out, e)
	}
	return out
}
