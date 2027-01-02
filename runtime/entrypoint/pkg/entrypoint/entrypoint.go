/*
Package entrypoint is the SSEBench container entrypoint as a library. It
starts the services a task container needs, runs the agent as the
unprivileged user "model", grades the result, and exits with the agent's exit
status.

What it does depends on the mode that --mode selects. The default binary,
cmd/ssebench-entrypoint, registers the built-in modes:

	sandbox  — Full orchestration: start daemon, MCP, agent, evaluator, OpenCode.
	sidecar  — Wait for external daemon, start MCP, agent, evaluator.
	harbor   — Serve the tools of an agent in another container, then capture its deliverable.

Another program can add modes by registering them before it calls [Main]:

	func main() {
		entrypoint.MustRegister(entrypoint.BuiltinModes()...)
		entrypoint.MustRegister(myMode{})
		entrypoint.Main()
	}

Usage:

	entrypoint [--mode NAME] [--] <command> [args...]

A mode can change how the entrypoint treats the container's streams and its
arguments, through [Config]. One that speaks a protocol over the container's
stdin and stdout keeps the entrypoint's log out of stdout ([Config.LogTo]),
and one that runs no agent takes no command ([Config.AgentCommandOptional]).
*/
package entrypoint

import (
	"fmt"
	"os"
	"strings"

	"github.com/urfave/cli/v2"
)

// DefaultMode is the mode used when --mode is not given.
const DefaultMode = "sandbox"

// Version is reported by --version. The default binary sets it from its
// build-time version.
var Version = "dev"

// Main runs the entrypoint with the process arguments and exits with the
// status of the selected mode.
func Main() {
	os.Exit(Run(os.Args))
}

// Run runs the entrypoint with args, where args[0] is the program name, and
// returns the exit status.
func Run(args []string) int {
	status := 0
	app := &cli.App{
		Name:      "entrypoint",
		Usage:     "SSEBench container entrypoint",
		Version:   Version,
		ArgsUsage: "[--] [command [args...]]",
		Flags: []cli.Flag{
			&cli.StringFlag{
				Name:  "mode",
				Value: DefaultMode,
				Usage: "execution mode: " + strings.Join(Modes(), ", "),
			},
		},
		Action: func(c *cli.Context) error {
			initLogger("ssebench", os.Stdout, debugLogging())
			status = runMode(c.String("mode"), c.Args().Slice())
			return nil
		},
	}

	if err := app.Run(args); err != nil {
		logger.Error(err.Error())
		return 1
	}
	return status
}

// debugLogging reports whether SSE_DEBUG asks for debug logs.
func debugLogging() bool {
	return os.Getenv("SSE_DEBUG") != ""
}

// runMode sets up the runtime for the named mode, runs it, and stops the
// services it started.
func runMode(name string, agentCmd []string) int {
	m, ok := Lookup(name)
	if !ok {
		logger.Error("Unknown mode", "mode", name, "valid", strings.Join(Modes(), ", "))
		return 1
	}

	cfg := defaultConfig()
	if c, ok := m.(Configurer); ok {
		c.Configure(&cfg)
	}
	cfg.applyEnvOverrides()

	// A mode that keeps stdout for itself must not get log lines there, not
	// even the errors below. With LogToFile they go to stderr until the results
	// directory exists to hold the log.
	out := cfg.LogTo.stream()
	if out == nil {
		out = os.Stderr
	}
	initLogger("ssebench", out, debugLogging())

	// Before anything starts.
	setGOMAXPROCS()
	if err := restoreAgentUser(); err != nil {
		logger.Error("Failed to unlock the agent's user", "err", err)
		return 1
	}
	agentSettings, err := takeAgentSettings(cfg.ResultsPath)
	if err != nil {
		logger.Error("Invalid agent settings", "err", err)
		return 1
	}
	if err := publishAgentSettings(cfg.AgentSettingsDir, agentSettings); err != nil {
		logger.Error("Failed to give the agent its settings", "err", err)
		return 1
	}
	if cfg.ArchivePath == "" {
		logger.Error("SSE_ARCHIVE environment variable is required")
		return 1
	}
	if len(agentCmd) == 0 && !cfg.AgentCommandOptional {
		logger.Error(fmt.Sprintf("Usage: entrypoint [--mode %s] [--] <command> [args...]", strings.Join(Modes(), "|")))
		return 1
	}

	// Before any process starts, so none inherits the judge's key.
	hasJudge, err := stashJudge(cfg.ResultsPath, cfg.JudgePath)
	if err != nil {
		logger.Error("Failed to keep the judge's settings; the finding will not be judged", "err", err)
	}
	if hasJudge {
		// However the run ends, a kept container does not keep the key.
		defer os.Remove(cfg.JudgePath)
	}

	rt := newRuntime(cfg, agentCmd)
	rt.hasJudge = hasJudge
	rt.setupSignalHandler()

	if err := rt.setupArchive(); err != nil {
		logger.Error("Failed to setup archive", "err", err)
		return 1
	}
	rt.initLogFiles()
	// Registered first, so it runs last: cleanup still logs to the file.
	defer rt.logToFile()()

	defer rt.awaitSpend()
	defer rt.cleanup()
	// Registered after cleanup, so it runs before it (defers are LIFO): a
	// plugin that talks to the daemon still has it while it finishes.
	defer rt.finishPlugins()

	if err := rt.loadPlugins(); err != nil {
		logger.Error("Invalid plugin configuration", "err", err)
		return 1
	}

	return m.Run(rt)
}
